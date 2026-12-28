"""Shared test fixtures.

Every test runs against a throw-away SQLite database and a throw-away
work directory, so the suite never touches a real engagement.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture(scope="session")
def web_bundle(tmp_path_factory):
    """A minimal stand-in for the built PWA.

    The suite must not depend on the front end having been built, so a tiny
    bundle is generated once and served for the duration of the session.
    """

    dist = tmp_path_factory.mktemp("web-dist")
    (dist / "index.html").write_text(
        "<!DOCTYPE html><html><head><title>Anonymous V1.5</title></head>"
        "<body><div id='root'></div></body></html>",
        encoding="utf-8",
    )
    return dist


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch, web_bundle):
    """Point the platform at a temporary database and work root."""

    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("WORK_ROOT", str(tmp_path / "work"))
    # The suite must never reach a real model, whether or not an Ollama server
    # happens to be running on the host.  Port 9 is the discard port: the
    # connection is refused immediately, so a stray call fails fast instead of
    # generating a real engagement.
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("MAX_TOOL_ROUNDS", "3")
    monkeypatch.setenv("WEB_DIST", str(web_bundle))
    # The API tests exercise the chat surface, not a live sweep: a real salvo
    # fires a thousand commands and would outlive the test.  Salvo behaviour
    # is covered directly in test_salvo.py against a fake executor.
    monkeypatch.setenv("MISSION_MODE", "hermes")
    monkeypatch.setenv("AGENT_COMMAND_TIMEOUT", "2")
    monkeypatch.setenv("STEP_TIMEOUT", "5")

    from app.config import reload_settings
    from app.db import init_db, reset_engine

    reload_settings()
    reset_engine()
    init_db()

    yield

    from app.bus import reset_bus
    from app.db import reset_engine as _reset_engine
    from app.executor import reset_executor
    from app.orchestrator.captain import reset_captain
    from app.orchestrator.dedup import reset_dedup
    from app.orchestrator.hermes import reset_hermes

    reset_executor()
    reset_dedup()
    reset_hermes()
    reset_captain()
    reset_bus()
    _reset_engine()
    reload_settings()


@pytest.fixture
def client():
    """A FastAPI test client."""

    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def dedup():
    """A fresh deduplication engine."""

    from app.orchestrator.dedup import DedupEngine

    return DedupEngine()


@pytest.fixture
def executor():
    """A fresh executor."""

    from app.executor import Executor

    return Executor()
