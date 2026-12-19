"""The Captain.

The Captain owns the engagement: it turns an objective into a plan, hands
each step to the specialist that fits it, collects the results and re-plans
when a step comes back empty.  The plan is stored on the task so the UI can
render it and so a resumed task keeps its shape.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from ..bus import EventBus, get_bus
from ..config import Settings, get_settings
from ..db import Task, session_scope, utcnow
from .agents import AGENT_NAMES, best_agent_for, get_agent
from .hermes import HermesLoop, LoopResult

JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)


@dataclass
class PlanStep:
    """One step of the engagement plan."""

    id: str
    agent: str
    objective: str
    status: str = "pending"
    summary: str = ""
    depends_on: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "agent": self.agent,
            "objective": self.objective,
            "status": self.status,
            "summary": self.summary,
            "depends_on": self.depends_on,
        }


@dataclass
class Plan:
    """A full engagement plan."""

    steps: list[PlanStep] = field(default_factory=list)
    source: str = "heuristic"

    def to_dict(self) -> dict[str, Any]:
        return {"steps": [step.to_dict() for step in self.steps], "source": self.source}

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    @staticmethod
    def from_json(text: str) -> "Plan":
        try:
            payload = json.loads(text or "{}")
        except (TypeError, ValueError):
            return Plan()
        steps = []
        for index, raw in enumerate(payload.get("steps", [])):
            steps.append(
                PlanStep(
                    id=str(raw.get("id", f"s{index + 1}")),
                    agent=str(raw.get("agent", "VULN")).upper(),
                    objective=str(raw.get("objective", "")),
                    status=str(raw.get("status", "pending")),
                    summary=str(raw.get("summary", "")),
                    depends_on=list(raw.get("depends_on", [])),
                )
            )
        return Plan(steps=steps, source=payload.get("source", "unknown"))


def parse_plan(text: str) -> list[dict[str, Any]]:
    """Extract a plan array from a model answer."""

    if not text:
        return []
    candidates: list[str] = list(JSON_BLOCK_RE.findall(text))
    array = ARRAY_RE.search(text)
    if array:
        candidates.append(array.group(0))
    for candidate in candidates:
        try:
            payload = json.loads(candidate.strip())
        except (TypeError, ValueError):
            continue
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict) and isinstance(payload.get("steps"), list):
            return [item for item in payload["steps"] if isinstance(item, dict)]
    return []


#: The default shape of an engagement, used when the model cannot plan.
DEFAULT_SEQUENCE: tuple[tuple[str, str], ...] = (
    ("VULN", "Enumerate the exposed surface and map every service to known weaknesses."),
    ("WEBAPP", "Map the web application: routes, parameters, technologies and access control."),
    ("PEN", "Test credentials, session handling and privilege boundaries on what was found."),
    ("EXPLOIT", "Turn the strongest confirmed weakness into a working proof of concept."),
    ("CODING", "Build the supporting scripts and parsers the engagement needs."),
)



@dataclass
class Captain:
    """Plans, dispatches and re-plans an engagement."""

    settings: Settings = field(default_factory=get_settings)
    bus: EventBus = field(default_factory=get_bus)
    hermes: HermesLoop = field(default_factory=HermesLoop)

    # -- planning -------------------------------------------------------

    async def plan(self, objective: str, *, scope: str = "", context: str = "") -> Plan:
        """Ask the model for a plan; fall back to the default sequence."""

        prompt = (
            "Break the objective below into 3 to 6 concrete steps. "
            "Assign each step to exactly one of these agents: "
            + ", ".join(AGENT_NAMES)
            + ". Reply with a JSON array only, where each element is an "
            'object with the keys "agent" and "objective". No prose, no code fence.\n\n'
            f"Objective:\n{objective}\n"
            + (f"\nScope: {scope}\n" if scope else "")
            + (f"\nContext:\n{context}\n" if context else "")
        )

        try:
            response = await self.hermes._call_model(
                {
                    "model": self.settings.ollama_model,
                    "messages": [
                        {
                            "role": "system",
                            "content": "You are the Captain of a penetration test. "
                            "You reply with JSON only.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": self.settings.ollama_temperature,
                    "stream": False,
                }
            )
            message = (response.get("choices") or [{}])[0].get("message") or {}
            parsed = parse_plan(message.get("content") or "")
        except Exception:  # pragma: no cover - planning is best effort
            parsed = []

        if not parsed:
            return self._default_plan()

        steps: list[PlanStep] = []
        for index, raw in enumerate(parsed):
            agent = str(raw.get("agent", "")).upper()
            if agent not in AGENT_NAMES:
                owner = best_agent_for(str(raw.get("objective", "")))
                agent = owner.name if owner else "VULN"
            objective_text = str(raw.get("objective") or raw.get("step") or "").strip()
            if not objective_text:
                continue
            steps.append(PlanStep(id=f"s{index + 1}", agent=agent, objective=objective_text))

        if not steps:
            return self._default_plan()

        return Plan(steps=steps, source="model")

    @staticmethod
    def _default_plan() -> Plan:
        """The engagement shape used when the model cannot plan."""

        return Plan(
            steps=[
                PlanStep(id=f"s{index + 1}", agent=agent, objective=step_objective)
                for index, (agent, step_objective) in enumerate(DEFAULT_SEQUENCE)
            ],
            source="heuristic",
        )

    # -- dispatch -------------------------------------------------------

    async def dispatch(
        self,
        plan: Plan,
        *,
        task_id: str,
        scope: str = "",
        context: str = "",
        max_parallel: int | None = None,
    ) -> dict[str, LoopResult]:
        """Run every step of a plan and return the agent results."""

        semaphore = asyncio.Semaphore(
            max_parallel or max(1, self.settings.max_parallel_agents)
        )
        results: dict[str, LoopResult] = {}

        async def run_step(step: PlanStep) -> tuple[PlanStep, LoopResult]:
            async with semaphore:
                spec = get_agent(step.agent)
                self.bus.publish(
                    "plan.step",
                    {"step": step.to_dict(), "phase": "start"},
                    task_id=task_id,
                    agent=step.agent,
                )
                result = await self.hermes.run(
                    spec,
                    task_id=task_id,
                    objective=step.objective,
                    scope=scope,
                    context=context,
                )
                step.status = "done" if not result.error else "failed"
                step.summary = result.summary
                self.bus.publish(
                    "plan.step",
                    {"step": step.to_dict(), "phase": "end"},
                    task_id=task_id,
                    agent=step.agent,
                )
                return step, result

        for step in plan.steps:
            step.status = "running"

        for step, result in await asyncio.gather(*(run_step(s) for s in plan.steps)):
            results[step.agent] = result

        return results

    # -- engagement -----------------------------------------------------

    async def run(
        self,
        *,
        task_id: str,
        objective: str,
        scope: str = "",
        context: str = "",
        replan: bool = True,
    ) -> dict[str, Any]:
        """Plan, dispatch and (optionally) re-plan an engagement."""

        plan = await self.plan(objective, scope=scope, context=context)
        self._save_plan(task_id, plan)
        self.bus.publish(
            "plan.ready", {"plan": plan.to_dict()}, task_id=task_id, agent="CAPTAIN"
        )

        results = await self.dispatch(plan, task_id=task_id, scope=scope, context=context)

        if replan and self._needs_replan(plan):
            self.bus.publish(
                "plan.replan",
                {"reason": "a step returned nothing"},
                task_id=task_id,
                agent="CAPTAIN",
            )
            follow_up = Plan(
                steps=[
                    PlanStep(
                        id=f"r{index + 1}",
                        agent=step.agent,
                        objective=(
                            "Previous attempt was inconclusive. Try a materially "
                            f"different approach to: {step.objective}"
                        ),
                    )
                    for index, step in enumerate(plan.steps)
                    if not step.summary.strip()
                ],
                source="replan",
            )
            if follow_up.steps:
                self._save_plan(task_id, follow_up)
                self.bus.publish(
                    "plan.ready",
                    {"plan": follow_up.to_dict()},
                    task_id=task_id,
                    agent="CAPTAIN",
                )
                second = await self.dispatch(
                    follow_up, task_id=task_id, scope=scope, context=context
                )
                for agent, result in second.items():
                    results[agent] = result

        summary = self._summarize(results)
        with session_scope() as session:
            task = session.get(Task, task_id)
            if task is not None:
                task.summary = summary
                task.status = "completed"
                task.updated_at = utcnow()

        self.bus.publish(
            "task.complete", {"summary": summary}, task_id=task_id, agent="CAPTAIN"
        )
        return {
            "task_id": task_id,
            "plan": plan.to_dict(),
            "results": {agent: result.to_dict() for agent, result in results.items()},
            "summary": summary,
        }

    # -- helpers --------------------------------------------------------

    @staticmethod
    def _needs_replan(plan: Plan) -> bool:
        return any(not step.summary.strip() for step in plan.steps)

    @staticmethod
    def _summarize(results: dict[str, LoopResult]) -> str:
        lines: list[str] = []
        for agent, result in results.items():
            spec = get_agent(agent)
            lines.append(f"[{spec.emoji} {agent}] {result.summary or '(no summary)'}")
        return "\n\n".join(lines) if lines else "No agent produced a result."

    @staticmethod
    def _save_plan(task_id: str, plan: Plan) -> None:
        with session_scope() as session:
            task = session.get(Task, task_id)
            if task is not None:
                task.plan = plan.to_json()
                task.updated_at = utcnow()


_captain: Captain | None = None


def get_captain() -> Captain:
    """Return the process-wide Captain."""

    global _captain
    if _captain is None:
        _captain = Captain()
    return _captain


def reset_captain() -> None:
    """Drop the Captain.  Used by the test-suite."""

    global _captain
    _captain = None
