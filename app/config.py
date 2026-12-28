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
    max_plan_steps: int
    mission_mode: str
    mission_command_budget: int
    salvo_concurrency: int
    salvo_command_timeout: float
    salvo_idle_timeout: float
    salvo_time_budget: float
    salvo_progress_every: int
    plan_timeout: float
    agent_command_timeout: int
    step_timeout: float
    ask_timeout: float
    ask_max_tokens: int
    ask_history: int
    captain_files_max: int
    upload_max_bytes: int
    model_max_tokens: int
    model_num_ctx: int
    model_keep_alive: str
    model_turn_timeout: float
    disable_thinking: bool
    tool_output_chars: int
    captain_heartbeat: float
    work_root: Path
    db_path: Path
    command_timeout: int
    command_idle_timeout: int
    output_max_bytes: int
    corpus_min_tools: int
    event_history: int
    event_log: Path
    vnc_enabled: bool
    vnc_host: str
    vnc_port: int
    vnc_web_dir: Path
    vm_display: str
    vm_entrypoint: str
    cors_origins: str
    log_level: str
    web_dist: Path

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
        max_tool_rounds=_int("MAX_TOOL_ROUNDS", 3),
        max_parallel_tool_calls=_int("MAX_PARALLEL_TOOL_CALLS", 4),
        # Every planned step starts as soon as a slot is free.  The window is
        # narrower than the number of model slots, so a step never waits its
        # turn behind three others; every step is time-bounded as well.
        max_parallel_agents=_int("MAX_PARALLEL_AGENTS", 2),
        max_plan_steps=_int("MAX_PLAN_STEPS", 6),
        # A mission is a sweep, not a chat.  ``salvo`` is the default engine:
        # the Captain fixes the shape of the engagement and the specialists
        # fire a deterministic corpus of target-scoped commands, every one of
        # which is streamed to the console.  ``hermes`` keeps the older
        # model-driven tool loop for experiments.
        mission_mode=_str("MISSION_MODE", "salvo").lower(),
        # How many concrete commands one mission fires.  The salvo is built
        # from the engagement scope, so it does not depend on the model and
        # cannot come back short.
        mission_command_budget=_int("MISSION_COMMAND_BUDGET", 1000),
        # Commands inside a salvo run concurrently: the sweep is the point.
        salvo_concurrency=_int("SALVO_CONCURRENCY", 8),
        # One salvo command is bounded, so a wedged request cannot hold a
        # slot for the whole mission.  The budget must be longer than the
        # tools' own internal timeouts (nmap --host-timeout 120s, nikto 45s),
        # otherwise the platform kills the scan before the scan finishes and
        # reports a SIGTERM as if the tool had failed.
        salvo_command_timeout=_float("SALVO_COMMAND_TIMEOUT", 180.0),
        # How long a salvo command may stay silent before it is assumed
        # wedged.  Generous on purpose: a port sweep is quiet while it runs.
        salvo_idle_timeout=_float("SALVO_IDLE_TIMEOUT", 150.0),
        # The whole salvo is bounded as well.
        salvo_time_budget=_float("SALVO_TIME_BUDGET", 1800.0),
        salvo_progress_every=_int("SALVO_PROGRESS_EVERY", 25),
        # Planning is capped hard: a slow model must not delay the start of
        # the mission.  When the deadline passes the standard playbook is used.
        plan_timeout=_float("PLAN_TIMEOUT", 6.0),
        # An agent command that has produced no new line for this many seconds
        # is stopped.  The old default was an hour, which is indistinguishable
        # from a hang in the console.
        agent_command_timeout=_int("AGENT_COMMAND_TIMEOUT", 45),
        # A whole plan step is bounded too, so one wedged specialist cannot
        # hold the mission open forever.
        step_timeout=_float("STEP_TIMEOUT", 120.0),
        # A question to the Captain is answered from mission state within this
        # deadline, with or without the model.
        ask_timeout=_float("ASK_TIMEOUT", 1.5),
        # The Captain's chat box is a conversation, not a form: it carries the
        # operator's earlier questions so a follow-up has something to refer
        # back to, and it is allowed a longer, fuller answer than the
        # one-line status the console needs.
        ask_max_tokens=_int("ASK_MAX_TOKENS", 320),
        ask_history=_int("ASK_HISTORY", 8),
        # How many files the Captain will list for download, and how large an
        # upload may be.
        captain_files_max=_int("CAPTAIN_FILES_MAX", 50),
        upload_max_bytes=_int("UPLOAD_MAX_BYTES", 32 * 1024 * 1024),
        # A tool call is a command line, not an essay: the smaller budget is a
        # shorter decode and a round that ends sooner on a small model.
        model_max_tokens=_int("MODEL_MAX_TOKENS", 96),
        model_num_ctx=_int("MODEL_NUM_CTX", 4096),
        model_keep_alive=_str("MODEL_KEEP_ALIVE", "30m"),
        # One model turn is bounded.  On a CPU-bound 0.6B model a long decode
        # costs half a minute; when a turn overruns, the specialist falls back
        # to the next exact playbook command so the mission keeps moving.
        model_turn_timeout=_float("MODEL_TURN_TIMEOUT", 6.0),
        # Qwen3-family models spend their budget on hidden reasoning unless it
        # is switched off.  The shipped 0.6B model has no budget to spare.
        disable_thinking=_bool("DISABLE_THINKING", True),
        tool_output_chars=_int("TOOL_OUTPUT_CHARS", 900),
        captain_heartbeat=_float("CAPTAIN_HEARTBEAT", 15.0),
        work_root=_path("WORK_ROOT", "data/work"),
        db_path=_path("DB_PATH", "data/anonymous_v15.db"),
        # The total wall-clock budget for one command.
        command_timeout=_int("COMMAND_TIMEOUT", 3600),
        # How long a command may stay silent before it is assumed wedged.
        # This is separate from the total budget on purpose: a scanner says
        # nothing for a minute while it works, and killing it for the
        # silence turned every long scan into a SIGTERM.
        command_idle_timeout=_int("COMMAND_IDLE_TIMEOUT", 300),
        output_max_bytes=_int("OUTPUT_MAX_BYTES", 262144),
        corpus_min_tools=_int("CORPUS_MIN_TOOLS", 160),
        # A thousand commands produce more than five thousand transcript
        # lines; the bus keeps enough history that a reconnect or a page
        # reload still replays the whole engagement.
        event_history=_int("EVENT_HISTORY", 50000),
        # The same stream, as plain text, for the display inside the VM.
        event_log=_path("EVENT_LOG_PATH", str(_path("WORK_ROOT", "data/work") / "console.log")),
        # The VM screen: an X server inside the container, x11vnc and noVNC,
        # proxied over the platform's own port so one URL shows everything.
        vnc_enabled=_bool("VNC_ENABLED", True),
        vnc_host=_str("VNC_HOST", "127.0.0.1"),
        vnc_port=_int("VNC_PORT", 5900),
        vnc_web_dir=_path("VNC_WEB_DIR", "/usr/share/novnc"),
        # The X display the VM screen is drawn on.  The entrypoint exports it
        # before the API is started, so the default is only a fallback.
        vm_display=_str("VM_DISPLAY", os.environ.get("DISPLAY", ":1")),
        # The script that owns the container's display stack.  The restart
        # button on the VM screen calls it, because the script is where the
        # display is started and only one place should know how to bring it
        # back.
        vm_entrypoint=_str("VM_ENTRYPOINT", "/usr/local/bin/anon15-entrypoint"),
        cors_origins=_str("CORS_ORIGINS", "*"),
        log_level=_str("LOG_LEVEL", "info"),
        web_dist=_path("WEB_DIST", "web/out"),
    )


def reload_settings() -> Settings:
    """Drop the cache so a new process (or a test) picks up fresh env values."""

    get_settings.cache_clear()
    return get_settings()
