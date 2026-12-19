"""Central runtime configuration for Anonymous V1.5.

Every value is environment driven so the same image runs on Docker, Render or
a bare workstation.  Nothing here reads secrets from disk: the platform is
advisory by design and holds no credential store of its own.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _str(name: str, default: str) -> str:
    value = os.getenv(name)
    if value is None:
        return default
    value = value.strip()
    return value or default


def _int(name: str, default: int) -> int:
    try:
        return int(_str(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_str(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    return _str(name, "true" if default else "false").lower() in {"1", "true", "yes", "on"}


def _path(name: str, default: str) -> Path:
    raw = _str(name, default)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = REPO_ROOT / candidate
    return candidate


@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of the process configuration."""

    app_name: str
    version: str
    ollama_base_url: str
    ollama_model: str
    ollama_api_key: str
    ollama_timeout: float
    ollama_temperature: float
    max_tool_rounds: int
    max_parallel_tool_calls: int
    max_parallel_agents: int
    work_root: Path
    db_path: Path
    command_timeout: int
    output_max_bytes: int
    corpus_min_tools: int
    event_history: int
    cors_origins: str
    log_level: str
    apk_path: Path
    web_dist: Path
    assetlinks_origin: str
    android_package: str
    android_sha256: str

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins.strip()
        if raw in {"*", ""}:
            return ["*"]
        return [item.strip() for item in raw.split(",") if item.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Build the settings singleton from the environment."""

    return Settings(
        app_name=_str("APP_NAME", "Anonymous V1.5"),
        version=_str("APP_VERSION", "1.5.0"),
        ollama_base_url=_str("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/"),
        ollama_model=_str("OLLAMA_MODEL", "hf.co/Null-Guard/Qwen3-0.6B-Uncensored-GGUF:Q4_K_M"),
        ollama_api_key=_str("OLLAMA_API_KEY", "ollama"),
        ollama_timeout=_float("OLLAMA_TIMEOUT", 180.0),
        ollama_temperature=_float("OLLAMA_TEMPERATURE", 0.4),
        max_tool_rounds=_int("MAX_TOOL_ROUNDS", 8),
        max_parallel_tool_calls=_int("MAX_PARALLEL_TOOL_CALLS", 4),
        max_parallel_agents=_int("MAX_PARALLEL_AGENTS", 3),
        work_root=_path("WORK_ROOT", "data/work"),
        db_path=_path("DB_PATH", "data/anonymous_v15.db"),
        command_timeout=_int("COMMAND_TIMEOUT", 3600),
        output_max_bytes=_int("OUTPUT_MAX_BYTES", 262144),
        corpus_min_tools=_int("CORPUS_MIN_TOOLS", 160),
        event_history=_int("EVENT_HISTORY", 5000),
        cors_origins=_str("CORS_ORIGINS", "*"),
        log_level=_str("LOG_LEVEL", "info"),
        apk_path=_path("APK_PATH", "artifacts/AnonymousV1.5.apk"),
        web_dist=_path("WEB_DIST", "web/out"),
        assetlinks_origin=_str("ASSETLINKS_ORIGIN", ""),
        android_package=_str("ANDROID_PACKAGE", "com.one nessqbai.anonymousv15".replace(" ", "")),
        android_sha256=_str("ANDROID_SHA256", ""),
    )


def reload_settings() -> Settings:
    """Drop the cache so a new process (or a test) picks up fresh env values."""

    get_settings.cache_clear()
    return get_settings()
