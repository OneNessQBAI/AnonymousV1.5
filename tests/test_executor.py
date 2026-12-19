"""Tests for the command executor."""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from app.executor import Executor

IS_WINDOWS = os.name == "nt"
ECHO = "echo" if not IS_WINDOWS else "echo"


class TestNonInteractiveInjection:
    def test_injects_flag_when_missing(self, executor: Executor):
        assert executor.inject_non_interactive("nmap target").endswith("-Pn")

    def test_does_not_duplicate_flag(self, executor: Executor):
        command = executor.inject_non_interactive("nmap -Pn target")
        assert command.count("-Pn") == 1

    def test_unknown_tool_is_untouched(self, executor: Executor):
        assert executor.inject_non_interactive("my-own-script --x") == "my-own-script --x"

    def test_sqlmap_gets_batch(self, executor: Executor):
        assert "--batch" in executor.inject_non_interactive("sqlmap -u target")


class TestExecution:
    def test_runs_a_command_and_captures_output(self, executor: Executor):
        result = asyncio.run(executor.run(f"{ECHO} hello-anon15", task_id="t1"))
        assert result.exit_code == 0
        assert "hello-anon15" in result.stdout
        assert result.ok is True

    def test_writes_output_to_the_workdir(self, executor: Executor):
        result = asyncio.run(executor.run(f"{ECHO} transcript", task_id="t2"))
        assert os.path.exists(result.output_path)
        with open(result.output_path, encoding="utf-8", errors="replace") as handle:
            assert "transcript" in handle.read()

    def test_uses_a_per_task_workdir(self, executor: Executor):
        result = asyncio.run(executor.run(f"{ECHO} workdir", task_id="t3"))
        assert "t3" in result.cwd

    def test_failing_command_reports_exit_code(self, executor: Executor):
        command = "exit 3" if not IS_WINDOWS else "exit /b 3"
        result = asyncio.run(executor.run(command, task_id="t4"))
        assert result.exit_code != 0
        assert result.ok is False

    def test_missing_binary_is_reported(self, executor: Executor):
        result = asyncio.run(executor.run("definitely-not-a-real-binary-xyz", task_id="t5"))
        assert result.exit_code != 0
        assert result.ok is False
        assert result.stdout.strip()

    def test_streams_output_to_the_bus(self, executor: Executor):
        bus = executor.bus
        asyncio.run(executor.run(f"{ECHO} streamed", task_id="t6"))
        lines = [
            event
            for event in bus.history(limit=200)
            if event.type == "command.output"
        ]
        assert any("streamed" in str(event.data) for event in lines)

    def test_timeout_is_enforced(self, executor: Executor):
        sleep = (
            "sleep 5"
            if not IS_WINDOWS
            else "ping -n 6 127.0.0.1 > nul"
        )
        result = asyncio.run(executor.run(sleep, task_id="t7", timeout=1))
        assert result.timed_out is True
        assert result.ok is False
