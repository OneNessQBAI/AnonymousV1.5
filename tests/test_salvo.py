"""Tests for the mission salvo."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.executor import CommandResult
from app.orchestrator.salvo import (
    SalvoCommand,
    SalvoRunner,
    analyze_output,
    build_salvo,
    parse_scope,
)


class FakeExecutor:
    """Records every command and returns a prescribed result."""

    def __init__(self, output: str = "", exit_code: int = 0) -> None:
        self.calls: list[tuple[str, str]] = []
        self.output = output or (
            "HTTP/1.1 200 OK\nServer: Werkzeug/3.0.1\nroot:x:0:0:root:/root:/bin/bash"
        )
        self.exit_code = exit_code

    async def run(self, command, *, task_id, agent="operator", timeout=None, **kwargs):
        self.calls.append((agent, command))
        return CommandResult(
            command=command,
            exit_code=self.exit_code,
            stdout=self.output,
            output_path="",
            duration=0.01,
            cwd=".",
            command_id="fake",
        )

    def workdir(self, task_id: str) -> Path:
        return Path(".")


class TestScope:
    def test_host_and_port(self):
        host, port, url, scheme = parse_scope("10.0.0.5:8080")
        assert (host, port, scheme) == ("10.0.0.5", 8080, "http")
        assert url == "http://10.0.0.5:8080"

    def test_a_url_keeps_its_scheme(self):
        host, port, url, scheme = parse_scope("https://example.com")
        assert (host, port, scheme) == ("example.com", 443, "https")
        assert url == "https://example.com"

    def test_no_scope_sweeps_the_loopback_surface(self):
        host, port, url, _ = parse_scope("")
        assert host == "127.0.0.1"
        assert port == 8000
        assert url == "http://127.0.0.1:8000"


class TestBuildSalvo:
    def test_budget_is_exact(self):
        assert len(build_salvo("10.0.0.5:80", 250)) == 250

    def test_every_command_is_unique(self):
        commands = build_salvo("10.0.0.5:80", 400)
        assert len({command.command for command in commands}) == len(commands)

    def test_every_specialist_has_work(self):
        commands = build_salvo("10.0.0.5:80", 400)
        agents = {command.agent for command in commands}
        assert {"VULN", "EXPLOIT", "PEN", "CODING", "WEBAPP"} <= agents

    def test_every_command_is_target_scoped(self):
        commands = build_salvo("10.0.0.5:8080", 200)
        for command in commands:
            assert "10.0.0.5" in command.command or "10.0.0.5:8080" in command.command

    def test_a_mission_fires_a_thousand_by_default(self):
        from app.config import get_settings

        budget = get_settings().mission_command_budget
        commands = build_salvo("10.0.0.5:80", budget)
        assert len(commands) == budget
        assert len(commands) >= 1000


class TestFindings:
    def test_password_file_is_critical(self):
        findings = analyze_output("curl x", "/etc/passwd", "root:x:0:0:root:", 0)
        assert findings[0].severity == "critical"

    def test_command_injection_output_is_critical(self):
        findings = analyze_output(
            "curl x", "cmd", "uid=0(root) gid=0(root) groups=0(root)", 0
        )
        assert any(finding.severity == "critical" for finding in findings)

    def test_sensitive_path_answering_200_is_high(self):
        findings = analyze_output("curl x", "path /.env", "HTTP/1.1 200 OK", 0)
        assert any(finding.severity == "high" for finding in findings)

    def test_a_plain_200_is_not_a_finding(self):
        assert analyze_output("curl x", "path /about", "HTTP/1.1 200 OK") == []

    def test_an_evaluated_template_is_high(self):
        findings = analyze_output("curl x?t={{7*7}}", "ssti", "result: 49", 0)
        assert any(finding.severity == "high" for finding in findings)


class TestRunner:
    def test_runs_every_command_and_reports(self):
        commands = [
            SalvoCommand("VULN", "recon", "nmap x", "scan"),
            SalvoCommand("PEN", "auth", "curl y", "login"),
            SalvoCommand("CODING", "tooling", "python3 z", "script"),
        ]
        executor = FakeExecutor()
        progress: list[tuple[int, int]] = []
        finished: list[str] = []

        async def scenario():
            runner = SalvoRunner()
            return await runner.run(
                commands,
                task_id="task-salvo",
                scope="10.0.0.5:80",
                executor=executor,
                on_progress=lambda done, total, counters: progress.append((done, total)),
                on_agent_done=lambda agent, summary: finished.append(agent),
            )

        result = asyncio.run(scenario())
        assert result.total == 3
        assert result.completed == 3
        assert len(executor.calls) == 3
        assert progress[-1] == (3, 3)
        assert set(finished) == {"VULN", "PEN", "CODING"}
        assert set(result.summaries) == {"VULN", "PEN", "CODING"}

    def test_a_failed_command_is_counted(self):
        commands = [SalvoCommand("VULN", "recon", "nmap x", "scan")]
        executor = FakeExecutor(output="", exit_code=1)

        async def scenario():
            return await SalvoRunner().run(
                commands, task_id="task-fail", scope="10.0.0.5", executor=executor
            )

        result = asyncio.run(scenario())
        assert result.completed == 0
        assert result.failed == 1


class TestCaptainSalvo:
    def test_the_captain_fires_the_whole_salvo(self, monkeypatch):
        monkeypatch.setenv("MISSION_MODE", "salvo")
        monkeypatch.setenv("MISSION_COMMAND_BUDGET", "12")
        from app.config import reload_settings

        reload_settings()

        executor = FakeExecutor()
        monkeypatch.setattr("app.executor.get_executor", lambda: executor)

        from app.orchestrator.captain import Captain

        async def scenario():
            return await Captain().run(
                task_id="task-captain-salvo",
                objective="enumerate the target",
                scope="10.0.0.5:80",
                replan=False,
            )

        result = asyncio.run(scenario())
        assert len(executor.calls) == 12
        assert len(result["plan"]["steps"]) == 5
        assert all(step["status"] == "done" for step in result["plan"]["steps"])
        assert all(step["summary"] for step in result["plan"]["steps"])

