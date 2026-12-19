"""Orchestration layer: the Hermes agent loop, the Captain and the agents."""

from .agents import AGENTS, AGENT_NAMES, AgentSpec, get_agent, specialists
from .captain import Captain, Plan, PlanStep, get_captain, parse_plan
from .dedup import DedupEngine, get_dedup, normalize_command
from .hermes import HermesLoop, HermesMessage, LoopResult, ToolResult, get_hermes

__all__ = [
    "AGENTS",
    "AGENT_NAMES",
    "AgentSpec",
    "get_agent",
    "specialists",
    "Captain",
    "Plan",
    "PlanStep",
    "get_captain",
    "parse_plan",
    "DedupEngine",
    "get_dedup",
    "normalize_command",
    "HermesLoop",
    "HermesMessage",
    "LoopResult",
    "ToolResult",
    "get_hermes",
]
