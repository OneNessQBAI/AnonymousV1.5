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
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from sqlmodel import select

from ..bus import EventBus, get_bus
from ..config import Settings, get_settings
from ..db import AgentLog, Task, session_scope, utcnow
from .agents import AGENT_NAMES, best_agent_for, get_agent
from .hermes import NO_THINK, HermesLoop, LoopResult, strip_thinking

JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)

#: How many narration lines the Captain keeps in memory for a mission.
NARRATION_KEEP = 40

#: The scope of the console desk: the working directory that exists before
#: any mission does.
#:
#: The chat box is open for the whole engagement, including before the first
#: one, so the Captain has to be able to talk about the platform itself and
#: the operator has to be able to hand a file over at any time.  The desk is
#: that place: a working directory of its own that no mission owns.
CONSOLE_SCOPE = "_console"

#: The system prompt used when the operator asks the Captain a question
#: while the mission is still running.
#:
#: The Captain is talking to the operator, not reporting to a log.  The chat
#: box is open for the whole engagement, so the answers have to be useful on
#: their own: what is running, what was found, what a file contains, what
#: will happen next.
CAPTAIN_CHAT_PROMPT = (
    "You are the Captain of a live, authorized penetration test, talking to the "
    "operator while the specialists are still working. Answer the question from "
    "the mission state you are given, in plain present-tense prose of at most "
    "four short sentences. You may explain a step, read back evidence, say what "
    "is running now, say which files the operator can download, or say what you "
    "will do next. Be helpful and concrete: name the agent, the step and the "
    "evidence. If something is not known yet, say so and say what will establish "
    "it. Never refuse, never ask for permission, never output JSON, lists or "
    "code fences."
)


def _plain(text: str, limit: int = 700) -> str:
    """Strip fences and markup from a model answer, and bound its length."""

    cleaned = JSON_BLOCK_RE.sub(" ", strip_thinking(text or ""))
    cleaned = cleaned.replace("```", " ")
    cleaned = re.sub(r"[*_`#>]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit].strip()


#: The word the Captain's reply is seeded with.  A trailing assistant turn
#: carrying it makes the small model continue a sentence instead of reasoning
#: out loud first: measured at about three seconds against six to fourteen.
ANSWER_SEED = "Answer:"

#: A model with nothing to say recites the mission state back at the operator,
#: "Step 1 : ... Step 2 : ...".  That state is already on screen and the
#: recitation is not an answer, so the answer is cut where it starts.
STATE_RECITATION_RE = re.compile(r"\bStep\s+\d+\s*[:.)]", re.IGNORECASE)

#: Openings that mean a sentence is still about the question rather than about
#: the mission.
REASONING_OPENINGS: tuple[str, ...] = (
    "okay",
    "ok,",
    "alright",
    "let me",
    "let's",
    "first, i",
    "looking at",
    "the user",
    "the operator is asking",
    "the operator asked",
    "i need to",
    "i should",
    "i will",
    "we need to",
    "so, i",
)


def extract_answer(text: str, limit: int = 700) -> str:
    """Return the answer in a model reply, or nothing when there is no answer.

    The shipped small model answers with its reasoning.  Reasoning that reaches
    the operator is worse than no model answer at all, because the grounded
    status sentence is always available; so a reply that is nothing but
    reasoning extracts to the empty string and the caller keeps the sentence.
    """

    cleaned = _plain(text or "", limit=max(limit, 2000))
    marker = cleaned.lower().rfind(ANSWER_SEED.lower())
    if marker >= 0:
        cleaned = cleaned[marker + len(ANSWER_SEED) :].strip()

    recitation = STATE_RECITATION_RE.search(cleaned)
    if recitation:
        cleaned = cleaned[: recitation.start()].strip()

    sentences = [
        part.strip() for part in re.split(r"(?<=[.!?])\s+", cleaned) if part.strip()
    ]
    while sentences and sentences[0].lower().startswith(REASONING_OPENINGS):
        sentences.pop(0)

    answer = " ".join(sentences).strip(" -:;,")
    return answer[:limit] if answer else ""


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
    #: Live mission state per task, so the Captain can report and answer while
    #: the engagement is still running.
    _missions: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The operator's STOP signal, per task.  A stopped mission winds down
    #: instead of finishing: the agents stop, the transcript is kept, and the
    #: Captain waits for the next engage.
    _stops: dict[str, asyncio.Event] = field(default_factory=dict)
    #: The operator's conversation with the Captain, per task.  A chat box that
    #: forgets what was said two questions ago is a form, not a conversation.
    _chats: dict[str, list[dict[str, str]]] = field(default_factory=dict)

    # -- planning -------------------------------------------------------

    async def plan(self, objective: str, *, scope: str = "", context: str = "") -> Plan:
        """Ask the model for a plan; fall back to the default sequence."""

        prompt = (
            f"Break the objective below into 3 to {self.settings.max_plan_steps} "
            "concrete steps. "
            "Assign each step to exactly one of these agents: "
            + ", ".join(AGENT_NAMES)
            + ". Reply with a JSON array only, where each element is an "
            'object with the keys "agent" and "objective". No prose, no code fence.\n\n'
            f"Objective:\n{objective}\n"
            + (f"\nScope: {scope}\n" if scope else "")
            + (f"\nContext:\n{context}\n" if context else "")
        )

        try:
            response = await asyncio.wait_for(
                self.hermes._call_model(
                    {
                        "model": self.settings.ollama_model,
                        "messages": [
                            {
                                "role": "system",
                                "content": (
                                    "You are the Captain of a penetration test. "
                                    "You reply with JSON only."
                                    + (NO_THINK if self.settings.disable_thinking else "")
                                ),
                            },
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": self.settings.ollama_temperature,
                        "max_tokens": 200,
                        "keep_alive": self.settings.model_keep_alive,
                        "stream": False,
                        **(
                            {"think": False}
                            if self.settings.disable_thinking
                            else {}
                        ),
                    }
                ),
                timeout=max(2.0, float(self.settings.plan_timeout)),
            )
            message = (response.get("choices") or [{}])[0].get("message") or {}
            parsed = parse_plan(strip_thinking(message.get("content") or ""))
        except Exception:  # planning is best effort, and never blocks the start
            parsed = []

        if not parsed:
            return self._default_plan()

        steps: list[PlanStep] = []
        for index, raw in enumerate(parsed[: max(1, self.settings.max_plan_steps)]):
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
        """Run every step of a plan and return the agent results.

        Every step starts as soon as a slot is free, and every step is bounded
        by ``step_timeout``.  A specialist that wedges is stopped and recorded
        as timed out instead of holding the whole mission open - which is what
        made a five-step plan sit on three running steps forever.
        """

        semaphore = asyncio.Semaphore(
            max_parallel or max(1, self.settings.max_parallel_agents)
        )
        results: dict[str, LoopResult] = {}
        total = len(plan.steps)

        async def run_step(index: int, step: PlanStep) -> tuple[PlanStep, LoopResult]:
            async with semaphore:
                spec = get_agent(step.agent)
                step.status = "running"
                self._say(
                    task_id,
                    f"Step {index}/{total} - {spec.emoji} {step.agent} is working on: {step.objective}",
                    phase="step.start",
                )
                self.bus.publish(
                    "plan.step",
                    {"step": {**step.to_dict(), "phase": "start"}},
                    task_id=task_id,
                    agent=step.agent,
                )

                started = time.monotonic()
                try:
                    result = await asyncio.wait_for(
                        self.hermes.run(
                            spec,
                            task_id=task_id,
                            objective=step.objective,
                            scope=scope,
                            context=context,
                        ),
                        timeout=max(1.0, self.settings.step_timeout),
                    )
                except asyncio.TimeoutError:
                    result = LoopResult(
                        agent=step.agent,
                        rounds=0,
                        summary=(
                            f"{step.agent} ran past the "
                            f"{self.settings.step_timeout:.0f}s step budget and was stopped."
                        ),
                        duration=time.monotonic() - started,
                        error="step timeout",
                    )
                except Exception as exc:  # pragma: no cover - defensive
                    result = LoopResult(
                        agent=step.agent,
                        rounds=0,
                        summary=f"{step.agent} could not run: {exc}",
                        duration=time.monotonic() - started,
                        error=str(exc),
                    )

                elapsed = time.monotonic() - started
                if result.error == "step timeout":
                    step.status = "timeout"
                    self._say(
                        task_id,
                        f"Step {index}/{total} timed out after {elapsed:.0f}s - "
                        f"{step.agent} was stopped. Carrying on with the others.",
                        phase="step.timeout",
                    )
                elif result.error:
                    step.status = "failed"
                    self._say(
                        task_id,
                        f"Step {index}/{total} failed after {elapsed:.0f}s - "
                        f"{step.agent}: {self._clip(result.summary or result.error, 240)}",
                        phase="step.failed",
                    )
                else:
                    step.status = "done"
                    self._say(
                        task_id,
                        f"Step {index}/{total} done in {elapsed:.0f}s - "
                        f"{step.agent}: {self._clip(result.summary, 240)}",
                        phase="step.end",
                    )
                step.summary = result.summary
                # Persist the updated plan so a page reload or the task detail
                # endpoint shows the same statuses and evidence the live event
                # stream carried.  Without this the stored plan stayed
                # ``pending`` for the whole mission.
                self._save_plan(task_id, plan)

                self.bus.publish(
                    "plan.step",
                    {
                        "step": {
                            **step.to_dict(),
                            "phase": "end",
                            "duration": round(elapsed, 1),
                        }
                    },
                    task_id=task_id,
                    agent=step.agent,
                )
                return step, result

        for step, result in await asyncio.gather(
            *(run_step(index, step) for index, step in enumerate(plan.steps, start=1))
        ):
            results[step.agent] = result

        return results

    # -- salvo dispatch ---------------------------------------------------

    def _salvo_plan(self, commands: list[Any]) -> Plan:
        """Turn the mission's command list into a five-specialist plan."""

        counts: dict[str, int] = {}
        phases: dict[str, set[str]] = {}
        for command in commands:
            counts[command.agent] = counts.get(command.agent, 0) + 1
            phases.setdefault(command.agent, set()).add(command.phase)
        steps: list[PlanStep] = []
        for index, agent in enumerate(AGENT_NAMES, start=1):
            if not counts.get(agent):
                continue
            steps.append(
                PlanStep(
                    id=f"s{index}",
                    agent=agent,
                    objective=(
                        f"Fire {counts[agent]} commands "
                        f"({', '.join(sorted(phases[agent]))})."
                    ),
                )
            )
        return Plan(steps=steps, source="salvo")

    async def _dispatch_salvo(
        self,
        plan: Plan,
        commands: list[Any],
        *,
        task_id: str,
        scope: str,
    ) -> tuple[dict[str, LoopResult], Any]:
        """Run the salvo and map its result onto the plan and the transcript."""

        from .salvo import SalvoRunner

        mission = self._missions.get(task_id)
        if mission is not None:
            mission["phase"] = "salvo"

        steps_by_agent = {step.agent: step for step in plan.steps}
        total_steps = len(plan.steps)
        for index, step in enumerate(plan.steps, start=1):
            step.status = "running"
            spec = get_agent(step.agent)
            self.bus.publish(
                "plan.step",
                {"step": {**step.to_dict(), "phase": "start"}},
                task_id=task_id,
                agent=step.agent,
            )
            self._say(
                task_id,
                f"Step {index}/{total_steps} - {spec.emoji} {step.agent} is firing: "
                f"{step.objective}",
                phase="step.start",
            )

        def on_progress(
            done: int, total: int, counters: dict[str, dict[str, int]]
        ) -> None:
            if mission is not None:
                mission["commands_done"] = done
                mission["commands_total"] = total
            ok = sum(stats.get("ok", 0) for stats in counters.values())
            failed = sum(stats.get("failed", 0) for stats in counters.values())
            self.bus.publish(
                "salvo.progress",
                {
                    "done": done,
                    "total": total,
                    "ok": ok,
                    "failed": failed,
                    "agents": counters,
                },
                task_id=task_id,
                agent="CAPTAIN",
            )
            if done % 100 == 0 or done == total:
                self._say(
                    task_id,
                    f"{done}/{total} commands fired - {ok} ok, {failed} failed.",
                    phase="salvo",
                )

        def on_agent_done(agent: str, summary: str) -> None:
            step = steps_by_agent.get(agent)
            if step is None:
                return
            step.status = "done"
            step.summary = summary
            self._save_plan(task_id, plan)
            self.bus.publish(
                "plan.step",
                {"step": {**step.to_dict(), "phase": "end"}},
                task_id=task_id,
                agent=agent,
            )
            self._say(task_id, f"{agent}: {self._clip(summary, 260)}", phase="step.end")

        runner = SalvoRunner(settings=self.settings, bus=self.bus)
        result = await runner.run(
            commands,
            task_id=task_id,
            scope=scope,
            stop_event=self.stop_signal(task_id),
            on_progress=on_progress,
            on_agent_done=on_agent_done,
        )

        results: dict[str, LoopResult] = {}
        for agent, stats in result.per_agent.items():
            agent_findings = [
                {"severity": finding["severity"], "note": finding["note"]}
                for finding in result.findings
                if finding.get("agent") == agent
            ]
            for finding in result.findings:
                if finding.get("agent") != agent:
                    continue
                self.hermes._remember(
                    task_id,
                    f"{finding['note']} - {finding.get('evidence', '')}",
                    str(finding.get("severity", "info")),
                )
            results[agent] = LoopResult(
                agent=agent,
                rounds=stats.get("total", 0),
                summary=result.summaries.get(agent, ""),
                tool_calls=stats.get("total", 0),
                findings=agent_findings,
                duration=result.duration,
            )
        return results, result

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
        """Plan, dispatch and (optionally) re-plan an engagement.

        The mission is narrated while it runs.  The Captain says what it is
        about to do, what every step returned, and it keeps a heartbeat going
        so an operator watching the console is never left looking at a frozen
        plan with no explanation.
        """

        mission = self._track(task_id, objective=objective, scope=scope)
        salvo_mode = (self.settings.mission_mode or "").lower() in {"salvo", "sweep"}
        commands: list[Any] = []
        if salvo_mode:
            # A mission is a sweep: the command list is built from the scope,
            # not from the model, so the mission starts in milliseconds and
            # every one of its commands is real.
            from .salvo import build_salvo

            commands = build_salvo(scope, self.settings.mission_command_budget)
            plan = self._salvo_plan(commands)
            mission["commands_total"] = len(commands)
            mission["commands_done"] = 0
            self._say(
                task_id,
                f"Engagement accepted for {scope or 'the platform loopback surface'}. "
                f"Building a salvo of {len(commands)} commands now.",
                phase="planning",
                persist=True,
            )
        else:
            self._say(
                task_id,
                f"Engagement accepted for {scope or 'an unspecified target'}. I am planning now.",
                phase="planning",
                persist=True,
            )
            plan = await self.plan(objective, scope=scope, context=context)
        self._save_plan(task_id, plan)
        mission["plan"] = plan
        mission["phase"] = "dispatching"
        self.bus.publish(
            "plan.ready", {"plan": plan.to_dict()}, task_id=task_id, agent="CAPTAIN"
        )
        if salvo_mode:
            self._say(
                task_id,
                f"Salvo ready: {len(commands)} commands across {len(plan.steps)} "
                "specialists. Every command and every line of its output is "
                "streamed to this console as it runs.",
                phase="salvo",
                persist=True,
            )
        else:
            self._say(task_id, self._announce_plan(plan), phase="plan.ready", persist=True)

        heartbeat = asyncio.create_task(self._heartbeat(task_id))
        salvo_result = None
        try:
            if salvo_mode:
                results, salvo_result = await self._dispatch_salvo(
                    plan, commands, task_id=task_id, scope=scope
                )
            else:
                results = await self.dispatch(
                    plan, task_id=task_id, scope=scope, context=context
                )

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
                        mission["plan"] = follow_up
                        self._save_plan(task_id, follow_up)
                        self._say(
                            task_id,
                            f"{len(follow_up.steps)} step(s) came back empty. I am "
                            "sending a second attempt with a different approach.",
                            phase="replan",
                            persist=True,
                        )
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
        finally:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass

        summary = self._summarize(results)
        if salvo_result is not None:
            summary = (
                f"{summary}\n\nSalvo: {salvo_result.completed}/{salvo_result.total} "
                f"commands ok, {salvo_result.failed} failed, "
                f"{len(salvo_result.findings)} finding(s) in "
                f"{salvo_result.duration:.0f}s."
            )
        final_plan = mission.get("plan") or plan

        # A stopped mission is not a completed one.  The transcript and the
        # findings are kept, the task is marked stopped, and the Captain
        # stands by for the next engage.
        was_stopped = self.stopped(task_id)
        with session_scope() as session:
            task = session.get(Task, task_id)
            if task is not None:
                task.summary = summary
                task.status = "stopped" if was_stopped else "completed"
                task.updated_at = utcnow()

        mission["phase"] = "stopped" if was_stopped else "completed"
        mission["finished"] = time.monotonic()
        if was_stopped:
            self._say(
                task_id,
                self._closing_stopped(final_plan, results),
                phase="stopped",
                persist=True,
            )
            self.bus.publish(
                "task.stopped",
                {"summary": summary, "task_id": task_id},
                task_id=task_id,
                agent="CAPTAIN",
            )
            return {
                "task_id": task_id,
                "plan": final_plan.to_dict(),
                "results": {agent: result.to_dict() for agent, result in results.items()},
                "summary": summary,
                "stopped": True,
            }

        self._say(
            task_id,
            self._closing(final_plan, results),
            phase="complete",
            persist=True,
        )
        self.bus.publish(
            "task.complete", {"summary": summary}, task_id=task_id, agent="CAPTAIN"
        )
        return {
            "task_id": task_id,
            "plan": final_plan.to_dict(),
            "results": {agent: result.to_dict() for agent, result in results.items()},
            "summary": summary,
        }

    # -- helpers --------------------------------------------------------

    def stop_signal(self, task_id: str) -> asyncio.Event:
        """Return the operator's stop flag for a mission.

        The flag is created on demand and is never cleared by the Captain, so
        a stop stays in force until the mission winds down.
        """

        event = self._stops.get(task_id)
        if event is None:
            event = asyncio.Event()
            self._stops[task_id] = event
        return event

    def stopped(self, task_id: str) -> bool:
        """True when the operator has asked this mission to stop."""

        event = self._stops.get(task_id)
        return bool(event and event.is_set())

    def stop(self, task_id: str) -> dict[str, Any]:
        """STOP OP: halt every agent on a mission and wait for the next engage.

        The command does three things, in this order: it raises the stop flag
        so the running specialists wind down at their next checkpoint, it
        cancels the commands that are executing right now, and it marks the
        task as stopped so the console shows the truth.  The Captain stays
        available afterwards: the operator can ask it what happened and can
        start the next engagement.
        """

        from ..executor import get_executor

        event = self.stop_signal(task_id)
        already = event.is_set()
        event.set()

        cancelled = get_executor().cancel_task(task_id)

        mission = self._missions.get(task_id)
        if mission is not None:
            mission["phase"] = "stopped"
            mission["stopped_at"] = time.monotonic()
            plan = mission.get("plan")
            if isinstance(plan, Plan):
                for step in plan.steps:
                    if step.status == "running":
                        step.status = "stopped"

        with session_scope() as session:
            task = session.get(Task, task_id)
            if task is not None:
                task.status = "stopped"
                task.updated_at = utcnow()

        self.bus.publish(
            "task.stopped",
            {
                "task_id": task_id,
                "commands_stopped": cancelled,
                "already_stopped": already,
            },
            task_id=task_id,
            agent="CAPTAIN",
        )
        self._say(
            task_id,
            (
                f"Stop acknowledged. I halted the mission and stopped {cancelled} "
                "running command(s). The transcript and the findings are kept; "
                "I am standing by for your next engage."
            ),
            phase="stopped",
            persist=True,
        )
        return {
            "task_id": task_id,
            "stopped": True,
            "commands_stopped": cancelled,
            "already_stopped": already,
        }

    def resume(self, task_id: str) -> dict[str, Any]:
        """Clear the stop flag so the next engage starts clean."""

        self._stops.pop(task_id, None)
        return {"task_id": task_id, "stopped": False}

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

    # -- mission state and conversation ---------------------------------

    def _track(self, task_id: str, *, objective: str, scope: str) -> dict[str, Any]:
        """Register a mission so it can be reported on while it runs."""

        now = time.monotonic()
        mission: dict[str, Any] = {
            "task_id": task_id,
            "objective": objective,
            "scope": scope,
            "started": now,
            "last_say": now,
            "phase": "planning",
            "plan": None,
            "narration": [],
        }
        self._missions[task_id] = mission
        if len(self._missions) > 50:
            for key in sorted(
                self._missions, key=lambda item: self._missions[item]["started"]
            )[: len(self._missions) - 50]:
                self._missions.pop(key, None)
        return mission

    def _say(
        self,
        task_id: str,
        text: str,
        *,
        phase: str = "say",
        persist: bool = False,
    ) -> None:
        """Say one line to the operator and record it in the mission log."""

        text = (text or "").strip()
        if not text:
            return

        mission = self._missions.get(task_id)
        if mission is not None:
            narration = mission.setdefault("narration", [])
            narration.append(text)
            del narration[:-NARRATION_KEEP]
            mission["last_say"] = time.monotonic()

        self.bus.publish(
            "captain.say",
            {"text": text, "phase": phase},
            task_id=task_id,
            agent="CAPTAIN",
        )

        if persist:
            with session_scope() as session:
                session.add(
                    AgentLog(
                        task_id=task_id,
                        agent="CAPTAIN",
                        level="info",
                        message=text,
                    )
                )

    def say(
        self,
        task_id: str,
        text: str,
        *,
        phase: str = "say",
        persist: bool = False,
    ) -> None:
        """Public narration entry point, used by the routes."""

        self._say(task_id, text, phase=phase, persist=persist)

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        """One line of at most ``limit`` characters."""

        clean = re.sub(r"\s+", " ", (text or "").strip())
        if len(clean) <= limit:
            return clean
        return clean[: limit - 1].rstrip() + "..."

    def _announce_plan(self, plan: Plan) -> str:
        """Explain the plan in plain language, step by step."""

        steps = "; ".join(
            f"{index}) {step.agent} - {step.objective}"
            for index, step in enumerate(plan.steps, start=1)
        )
        origin = "the model" if plan.source == "model" else "the standard playbook"
        return (
            f"Plan ready from {origin}: {len(plan.steps)} steps. {steps}. "
            "Every step is starting now; I will report each result as it lands, "
            "and you can ask me anything in the meantime."
        )

    def _closing(self, plan: Plan, results: dict[str, LoopResult]) -> str:
        """The final report the Captain gives the operator."""

        total = len(plan.steps)
        done = sum(1 for step in plan.steps if step.status == "done")
        findings = [
            finding for result in results.values() for finding in result.findings
        ]
        parts = [f"Mission complete: {done}/{total} steps finished"]
        if findings:
            parts.append(f"{len(findings)} finding(s) recorded")
        headline = next(
            (
                self._clip(result.summary, 220)
                for result in results.values()
                if result.summary.strip()
            ),
            "",
        )
        if headline:
            parts.append(f"lead result - {headline}")
        parts.append("Ask me about any step and I will explain it")
        return ". ".join(parts) + "."

    def _closing_stopped(self, plan: Plan, results: dict[str, LoopResult]) -> str:
        """The report the Captain gives when the operator stopped the mission."""

        total = len(plan.steps)
        done = sum(1 for step in plan.steps if step.status in {"done", "failed", "timeout"})
        findings = [
            finding for result in results.values() for finding in result.findings
        ]
        parts = [f"Mission stopped: {done}/{total} steps had finished"]
        if findings:
            parts.append(f"{len(findings)} finding(s) were recorded and kept")
        parts.append("the transcript is saved")
        parts.append("ask me about anything I already know, or give me the next objective")
        return ". ".join(parts) + "."

    async def _heartbeat(self, task_id: str) -> None:
        """Keep the console alive while the specialists work."""

        interval = max(5.0, float(self.settings.captain_heartbeat))
        while True:
            await asyncio.sleep(interval)
            mission = self._missions.get(task_id)
            if mission is None or mission.get("phase") == "completed":
                return
            if time.monotonic() - float(mission.get("last_say", 0.0)) < interval:
                continue
            self._say(task_id, self.status(task_id)["sentence"], phase="heartbeat")

    def status(self, task_id: str) -> dict[str, Any]:
        """Return the live state of a mission without calling the model.

        This is the answer that is always available: it is derived from the
        plan and the running tasks, so it cannot fail while the mission runs.
        """

        mission = self._missions.get(task_id)
        if mission is None:
            return self._status_from_db(task_id)

        plan = mission.get("plan")
        steps = plan.steps if isinstance(plan, Plan) else []
        started = float(mission.get("started", time.monotonic()))
        finished = mission.get("finished")
        # A finished mission reports the time it took, not the time since it
        # started: otherwise the closing sentence keeps growing after the work
        # is over, which reads to an operator as "still running".
        elapsed = (float(finished) if finished else time.monotonic()) - started
        done = sum(1 for step in steps if step.status in {"done", "failed", "timeout"})

        state: dict[str, Any] = {
            "task_id": task_id,
            "objective": mission.get("objective", ""),
            "scope": mission.get("scope", ""),
            "phase": mission.get("phase", "running"),
            "elapsed": round(elapsed, 1),
            "total": len(steps),
            "done": done,
            "commands_done": int(mission.get("commands_done", 0)),
            "commands_total": int(mission.get("commands_total", 0)),
            "running": [
                {"id": step.id, "agent": step.agent, "objective": step.objective}
                for step in steps
                if step.status == "running"
            ],
            "steps": [
                {
                    "id": step.id,
                    "agent": step.agent,
                    "objective": step.objective,
                    "status": step.status,
                    "summary": step.summary,
                }
                for step in steps
            ],
            "narration": list(mission.get("narration", []))[-12:],
        }
        state["sentence"] = self._status_sentence(state, steps)
        return state

    def _status_sentence(self, state: dict[str, Any], steps: list[PlanStep]) -> str:
        """Turn mission state into one spoken sentence."""

        phase = state.get("phase", "running")
        elapsed = float(state.get("elapsed", 0.0))
        total = int(state.get("total", 0))
        done = int(state.get("done", 0))

        # The operator is talking to the Captain while the mission runs, so the
        # answer carries the freshest thing the Captain actually said as well
        # as the counts.  This is the instant answer - it never waits on the
        # model, which is what kept questions stuck behind the specialists.
        narration = [line for line in state.get("narration", []) if line]
        latest = f" Last update: {self._clip(narration[-1], 200)}" if narration else ""
        commands = ""
        if int(state.get("commands_total", 0)):
            commands = (
                f" Commands fired: {int(state.get('commands_done', 0))}"
                f"/{int(state.get('commands_total', 0))}."
            )

        if phase == "planning":
            return (
                f"I am still planning; {elapsed:.0f}s elapsed and nothing has "
                "run yet." + latest
            )
        if phase == "completed":
            return (
                f"The mission finished after {elapsed:.0f}s with {done}/{total} "
                "steps accounted for." + commands + latest
            )
        running = [
            f"{step.agent} on '{self._clip(step.objective, 60)}'"
            for step in steps
            if step.status == "running"
        ]
        if running:
            return (
                f"{done}/{total} steps complete, {elapsed:.0f}s elapsed."
                + commands
                + " Running now: " + "; ".join(running) + "." + latest
            )
        return (
            f"{done}/{total} steps complete, {elapsed:.0f}s elapsed; "
            "waiting on the remaining steps." + commands + latest
        )

    def _status_from_db(self, task_id: str) -> dict[str, Any]:
        """Rebuild a mission's shape from the database after a restart."""

        stored: dict[str, str] = {}
        with session_scope() as session:
            task = session.get(Task, task_id)
            if task is not None:
                # The values are read while the session is open, for the same
                # reason as in the console context: a row that is read after
                # its session is closed is detached, and a detached row asked
                # for its plan raises an error that takes the status down.
                stored = {
                    "plan": task.plan or "[]",
                    "status": task.status or "unknown",
                    "objective": task.objective or "",
                }

        if not stored:
            return {
                "task_id": task_id,
                "objective": "",
                "scope": "",
                "phase": "unknown",
                "elapsed": 0.0,
                "total": 0,
                "done": 0,
                "running": [],
                "steps": [],
                "narration": [],
                "missing": True,
                "sentence": "I have no mission with that id.",
            }

        plan = Plan.from_json(stored["plan"])
        done = sum(
            1 for step in plan.steps if step.status in {"done", "failed", "timeout"}
        )
        if plan.steps:
            sentence = (
                f"Mission is {stored['status']} with {done}/{len(plan.steps)} steps "
                "accounted for in the stored plan."
            )
        else:
            sentence = f"Mission is {stored['status']}; no plan was recorded for it."

        return {
            "task_id": task_id,
            "objective": stored["objective"],
            "scope": "",
            "phase": stored["status"],
            "elapsed": 0.0,
            "total": len(plan.steps),
            "done": done,
            "running": [],
            "steps": [
                {
                    "id": step.id,
                    "agent": step.agent,
                    "objective": step.objective,
                    "status": step.status,
                    "summary": step.summary,
                }
                for step in plan.steps
            ],
            "narration": [],
            "sentence": sentence,
        }

    # -- the Captain's file desk -----------------------------------------

    def files(self, task_id: str) -> list[dict[str, Any]]:
        """List the files the mission has produced, newest first.

        These are the artifacts the operator can pull: every command's
        captured output and every file an agent wrote.  The Captain offers
        them for download from its chat box, which is what "pull a file for
        me" means in practice.

        The listing is recursive because agents write into sub-directories,
        and because the operator's own uploads live under ``uploads/``.
        """

        from ..executor import get_executor

        workdir = get_executor().workdir(task_id)
        if not workdir.exists():
            return []

        entries: list[dict[str, Any]] = []
        try:
            for path in workdir.rglob("*"):
                if not path.is_file():
                    continue
                try:
                    relative = path.relative_to(workdir)
                except ValueError:  # pragma: no cover - symlinked escape
                    continue
                try:
                    stat = path.stat()
                except OSError:  # pragma: no cover - vanished mid-listing
                    continue
                name = relative.as_posix()
                entries.append(
                    {
                        "name": name,
                        "path": str(path),
                        "size": stat.st_size,
                        "modified": stat.st_mtime,
                        "url": f"/api/tasks/{task_id}/files/{quote(name)}",
                    }
                )
        except OSError:  # pragma: no cover - unreadable work directory
            return []

        entries.sort(key=lambda item: item["modified"], reverse=True)
        return entries[: max(1, self.settings.captain_files_max)]

    def desk_files(self) -> list[dict[str, Any]]:
        """The files on the console desk.

        The desk is the platform's own working directory: it exists before
        any mission does and outlives every one of them, so the operator can
        hand a file over at any time and take one back.  The listing is the
        ordinary mission listing pointed at the desk.
        """

        entries = self.files(CONSOLE_SCOPE)
        for entry in entries:
            entry["url"] = f"/api/desk/files/{quote(entry['name'])}"
        return entries

    def desk_file_path(self, name: str) -> Optional[Path]:
        """Resolve a file on the console desk."""

        return self.file_path(CONSOLE_SCOPE, name)

    def store_desk_upload(self, filename: str, payload: bytes) -> dict[str, Any]:
        """Put an operator's file on the console desk."""

        entry = self.store_upload(CONSOLE_SCOPE, filename, payload)
        entry["url"] = f"/api/desk/files/{quote(entry['name'])}"
        return entry

    def file_path(self, task_id: str, name: str) -> Optional[Path]:
        """Resolve a file inside a mission's working directory.

        The name may carry sub-directories, because agents write into them,
        but the resolved path is checked to be inside the work directory, so
        a request cannot walk out of it.
        """

        from ..executor import get_executor

        raw = (name or "").strip().replace("\\", "/")
        if not raw or raw.startswith("/"):
            return None
        parts = [part for part in raw.split("/") if part not in {"", "."}]
        if not parts or any(part == ".." for part in parts):
            return None

        workdir = get_executor().workdir(task_id).resolve()
        candidate = (workdir / Path(*parts)).resolve()
        try:
            candidate.relative_to(workdir)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def store_upload(self, task_id: str, filename: str, payload: bytes) -> dict[str, Any]:
        """Write an operator's file into the mission's working directory.

        The file lands under ``uploads/`` so the agents can find it, and it
        joins the ordinary artifact listing, so the operator can pull it back
        and the Captain can talk about it.
        """

        from ..executor import get_executor

        safe = Path(filename or "").name.strip().replace("\x00", "")
        if not safe or safe in {".", ".."}:
            safe = "upload.bin"
        # A name that would escape the upload directory is refused outright.
        if "/" in safe or "\\" in safe:
            safe = Path(safe).name or "upload.bin"

        workdir = get_executor().workdir(task_id)
        target_dir = workdir / "uploads"
        target_dir.mkdir(parents=True, exist_ok=True)

        target = target_dir / safe
        counter = 1
        while target.exists():
            target = target_dir / f"{Path(safe).stem}-{counter}{Path(safe).suffix}"
            counter += 1
            if counter > 1000:  # pragma: no cover - pathological
                break

        target.write_bytes(payload)
        stat = target.stat()
        relative = target.relative_to(workdir).as_posix()
        return {
            "name": relative,
            "path": str(target),
            "size": stat.st_size,
            "modified": stat.st_mtime,
            "url": f"/api/tasks/{task_id}/files/{quote(relative)}",
        }

    # -- conversation ----------------------------------------------------

    def chat_history(self, task_id: str) -> list[dict[str, str]]:
        """The operator's conversation with this mission's Captain."""

        return list(self._chats.get(task_id, []))

    def _remember_chat(self, task_id: str, role: str, text: str) -> None:
        history = self._chats.setdefault(task_id, [])
        history.append({"role": role, "content": text})
        keep = max(2, self.settings.ask_history)
        if len(history) > keep:
            del history[:-keep]

    def _chat_context(self, task_id: str, state: dict[str, Any]) -> str:
        """The mission state, the files and the recent conversation.

        The Captain's chat box is asked to answer anything the operator asks
        about the engagement, so it is given the plan, the findings, the
        artifacts on disk and what has already been said.
        """

        context = self._mission_context(task_id, state)
        files = self.files(task_id)
        if files:
            listed = ", ".join(f"{item['name']} ({item['size']}B)" for item in files[:20])
            context += f"\n\nFiles available to the operator ({len(files)}): {listed}"
        history = self._chats.get(task_id, [])
        if history:
            recent = "\n".join(
                f"{entry['role']}: {entry['content']}" for entry in history[-6:]
            )
            context += f"\n\nConversation so far:\n{recent}"
        return context

    def _mission_context(self, task_id: str, state: dict[str, Any]) -> str:
        """Render the mission state compactly enough for a 0.6B model."""

        lines = [
            f"Objective: {state.get('objective', '')}",
            f"Scope: {state.get('scope', '') or 'unspecified'}",
            f"Phase: {state.get('phase', '')}",
            f"Elapsed: {float(state.get('elapsed', 0.0)):.0f}s",
            f"Steps complete: {state.get('done', 0)}/{state.get('total', 0)}",
        ]
        if int(state.get("commands_total", 0)):
            lines.append(
                f"Commands fired: {state.get('commands_done', 0)}"
                f"/{state.get('commands_total', 0)}"
            )
        for step in state.get("steps", [])[:8]:
            lines.append(
                f"- {step['id']} {step['agent']} [{step['status']}] {step['objective']}"
            )
            if step.get("summary"):
                lines.append(f"  evidence: {self._clip(step['summary'], 320)}")
        for line in state.get("narration", [])[-6:]:
            lines.append(f"- said: {line}")
        for note in self.hermes.notes(task_id)[-6:]:
            lines.append(
                f"- finding [{note.get('severity', 'info')}]: {note.get('note', '')}"
            )
        return "\n".join(lines)

    # -- the console desk -------------------------------------------------

    def console_context(self) -> str:
        """The platform's own state, for a question with no mission behind it.

        The chat box is open before the first engagement and after the last
        one, so the Captain has to be able to answer about the platform: what
        it can do, what it is doing now, what is on the desk.  The answer is
        built here, from the state itself, so it is never empty.
        """

        from ..db import Task, session_scope
        from ..tools import tool_count

        lines = [
            "No mission is running. The operator is talking to the platform itself.",
            f"Tools in the corpus: {tool_count()}",
            f"Mission mode: {self.settings.mission_mode}",
            f"Command budget per mission: {self.settings.mission_command_budget}",
        ]
        recent: list[tuple[str, str, str]] = []
        try:
            with session_scope() as session:
                missions = (
                    session.exec(
                        select(Task)
                        .order_by(Task.created_at.desc())
                        .limit(5)
                    )
                    .all()
                )
                # The values are read while the session is open.  A row that
                # is read after the session is closed is detached, and asking
                # a detached row for its status raises an error that takes
                # the whole answer down.
                recent = [
                    (mission.id or "", mission.status or "", mission.objective or "")
                    for mission in missions
                ]
        except Exception:  # pragma: no cover - the database may not be ready
            recent = []
        for mission_id, status, objective in recent:
            lines.append(
                f"- recent mission {mission_id[:8]}: {status} - {objective[:120]}"
            )
        files = self.desk_files()
        if files:
            listed = ", ".join(f"{item['name']} ({item['size']}B)" for item in files[:20])
            lines.append(f"Files on the desk ({len(files)}): {listed}")
        history = self._chats.get(CONSOLE_SCOPE, [])
        if history:
            recent = "\n".join(
                f"{entry['role']}: {entry['content']}" for entry in history[-6:]
            )
            lines.append(f"Conversation so far:\n{recent}")
        return "\n".join(lines)

    async def answer_console(self, question: str) -> dict[str, Any]:
        """Answer an operator question when no mission is running.

        The answer is grounded in the platform's own state: the tool corpus,
        the mission mode, the recent missions and the files on the desk.  The
        model is asked to phrase it; if it is busy or unreachable, the
        grounded answer goes out instead, because an answer that always
        arrives is worth more than a better answer that sometimes does not.
        """

        question = (question or "").strip()
        context = self.console_context()
        answer = ""
        source = "status"
        pending = False

        if question:
            self._remember_chat(CONSOLE_SCOPE, "operator", question)
            try:
                response = await asyncio.wait_for(
                    self.hermes._call_model(
                        self._chat_payload(
                            question, context, max(96, self.settings.ask_max_tokens)
                        )
                    ),
                    timeout=max(1.5, float(self.settings.ask_timeout)),
                )
                message = (response.get("choices") or [{}])[0].get("message") or {}
                answer = extract_answer(message.get("content") or "")
                source = "model" if answer else "status"
            except asyncio.TimeoutError:
                pending = True
                asyncio.create_task(
                    self._answer_later(CONSOLE_SCOPE, question, context)
                )
            except Exception:  # pragma: no cover - the fallback is the point
                answer = ""

        if not answer:
            answer = self._console_sentence()
            source = "status"

        self._remember_chat(CONSOLE_SCOPE, "captain", answer)
        return {
            "task_id": None,
            "answer": answer,
            "source": source,
            "pending": pending,
            "phase": "console",
            "stopped": False,
            "files": self.desk_files(),
            "history": self.chat_history(CONSOLE_SCOPE),
        }

    def _console_sentence(self) -> str:
        """The answer the platform gives when the model is not answering."""

        from ..tools import tool_count

        return (
            f"I am the Captain of this platform and no mission is running. "
            f"{tool_count()} tools are loaded, the mission mode is "
            f"{self.settings.mission_mode}, and I will plan, dispatch and "
            f"report on an engagement as soon as you give me a target and an "
            f"objective. Ask me what a step did, or give me the next objective."
        )

    async def answer(self, task_id: str, question: str) -> dict[str, Any]:
        """Answer an operator question about a running mission.

        The mission state is built here, not by the model, so the answer is
        grounded and the fallback is always available: if the model is busy,
        unreachable or slow, the Captain still reports what is happening.

        The answer is part of a conversation.  The question and the reply are
        kept, so a follow-up such as "and the third one?" is answered in the
        context of what came before it rather than in isolation.
        """

        question = (question or "").strip()
        state = self.status(task_id)
        if state.get("missing"):
            return {
                "task_id": task_id,
                "answer": state["sentence"],
                "source": "captain",
                "phase": "unknown",
                "files": [],
                "history": [],
            }
        if not question:
            return {
                "task_id": task_id,
                "answer": state["sentence"],
                "source": "status",
                "phase": state["phase"],
                "files": self.files(task_id),
                "history": self.chat_history(task_id),
            }

        self._remember_chat(task_id, "operator", question)
        context = self._chat_context(task_id, state)
        files = self.files(task_id)
        answer = ""
        source = "status"
        pending = False
        try:
            # A question is answered from mission state in milliseconds.  The
            # model gets a short window to phrase it better; if it is busy
            # generating for the specialists the grounded answer goes out now
            # and the model's version follows on the event stream.
            response = await asyncio.wait_for(
                self.hermes._call_model(
                    self._chat_payload(
                        question, context, max(96, self.settings.ask_max_tokens)
                    )
                ),
                timeout=max(1.5, float(self.settings.ask_timeout)),
            )
            message = (response.get("choices") or [{}])[0].get("message") or {}
            answer = extract_answer(message.get("content") or "")
            source = "model" if answer else "status"
        except asyncio.TimeoutError:
            # Never make the operator wait for a busy model.  The state answer
            # goes out now; the fuller answer follows on the event stream.
            pending = True
            asyncio.create_task(self._answer_later(task_id, question, context))
        except Exception:  # pragma: no cover - the fallback is the point
            answer = ""

        if not answer:
            answer = state["sentence"]
            source = "status"

        self._remember_chat(task_id, "captain", answer)
        self._say(task_id, answer, phase="answer", persist=True)
        return {
            "task_id": task_id,
            "answer": answer,
            "source": source,
            "pending": pending,
            "phase": state["phase"],
            "elapsed": state["elapsed"],
            "done": state["done"],
            "total": state["total"],
            "commands_done": state.get("commands_done", 0),
            "commands_total": state.get("commands_total", 0),
            "stopped": self.stopped(task_id),
            "files": files,
            "history": self.chat_history(task_id),
        }

    def _chat_payload(
        self, question: str, context: str, max_tokens: int
    ) -> dict[str, Any]:
        """Build the payload for one conversational turn with the Captain."""

        return {
            "model": self.settings.ollama_model,
            "messages": [
                {
                    "role": "system",
                    "content": CAPTAIN_CHAT_PROMPT
                    + (NO_THINK if self.settings.disable_thinking else ""),
                },
                {
                    "role": "user",
                    "content": (
                        f"Mission state:\n{context}\n\n"
                        f"Operator question: {question}"
                    ),
                },
                # The reply continues this turn.  Without the seed the small
                # model reasons about the question first and never reaches an
                # answer inside the budget.
                {"role": "assistant", "content": ANSWER_SEED},
            ],
            "temperature": 0.3,
            "max_tokens": max_tokens,
            "keep_alive": self.settings.model_keep_alive,
            "stream": False,
            **(({"think": False}) if self.settings.disable_thinking else {}),
        }

    async def _answer_later(self, task_id: str, question: str, context: str) -> None:
        """Deliver the model's answer after the quick status reply.

        Only an answer that survives extraction is published.  A reply that is
        nothing but reasoning is dropped: the operator already has the grounded
        status sentence, and a stream of the model's thinking is not an answer.
        """

        try:
            response = await asyncio.wait_for(
                self.hermes._call_model(self._chat_payload(question, context, 128)),
                timeout=max(30.0, float(self.settings.ollama_timeout)),
            )
            message = (response.get("choices") or [{}])[0].get("message") or {}
            text = extract_answer(message.get("content") or "")
        except Exception:  # pragma: no cover - the status answer already went out
            return
        if text:
            self._say(task_id, text, phase="answer.detail", persist=True)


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
