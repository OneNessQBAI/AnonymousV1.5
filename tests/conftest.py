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


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """Point the platform at a temporary database and work root."""

    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("WORK_ROOT", str(tmp_path / "work"))
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("MAX_TOOL_ROUNDS", "3")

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
