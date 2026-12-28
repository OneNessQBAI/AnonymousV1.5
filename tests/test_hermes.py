"""Tests for the Hermes loop and the Captain."""

from __future__ import annotations

import asyncio
import dataclasses
import json

from app.orchestrator.agents import AGENT_NAMES, get_agent, specialists
from app.orchestrator.captain import (
    Captain,
    Plan,
    PlanStep,
    extract_answer,
    parse_plan,
)
from app.orchestrator.hermes import (
    TOOL_SEED,
    HermesLoop,
    LoopResult,
    coerce_prose_to_calls,
    command_examples,
    is_trivial_command,
    repair_command,
    strip_thinking,
)


def make_transport(responses):
    """Build a transport that returns the given responses in order."""

    queue = list(responses)

    async def transport(payload):
        return queue.pop(0) if queue else {"choices": [{"message": {"content": "done"}}]}

    return transport


def tool_response(name, arguments, call_id="call_1"):
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments),
                            },
                        }
                    ],
                }
            }
        ]
    }


class TestAgents:
    def test_five_specialists(self):
        assert len(specialists()) == 5
        assert AGENT_NAMES == ("VULN", "EXPLOIT", "PEN", "CODING", "WEBAPP")

    def test_captain_exists(self):
        assert get_agent("CAPTAIN").name == "CAPTAIN"

    def test_agents_are_addressable_case_insensitively(self):
        assert get_agent("vuln").name == "VULN"

    def test_unknown_agent_raises(self):
        try:
            get_agent("NOPE")
        except KeyError:
            return
        raise AssertionError("expected KeyError")

    def test_prompts_state_the_advisory_policy(self):
        for spec in specialists():
            assert "RECORD and a BADGE" in spec.system_prompt

    def test_every_specialist_has_its_own_command_examples(self):
        firsts = {spec.command_hints[0] for spec in specialists()}
        assert len(firsts) == len(specialists())
        assert get_agent("VULN").command_hints[0].startswith("nmap")


class TestProseCoercion:
    def test_fenced_block_becomes_a_tool_call(self):
        calls = coerce_prose_to_calls("Let me scan:\n```bash\nnmap -sV target\n```")
        assert len(calls) == 1
        assert json.loads(calls[0]["function"]["arguments"])["command"] == "nmap -sV target"

    def test_plain_prose_is_not_coerced(self):
        assert coerce_prose_to_calls("I found an open port 22.") == []

    def test_duplicates_are_collapsed(self):
        calls = coerce_prose_to_calls("```bash\ncurl https://x\ncurl https://x\n```")
        assert len(calls) == 1

    def test_a_quoted_command_becomes_a_tool_call(self):
        calls = coerce_prose_to_calls(
            'Call the shell function with the command: "ls -la" to list the directory.'
        )
        assert len(calls) == 1
        assert json.loads(calls[0]["function"]["arguments"])["command"] == "ls -la"

    def test_a_non_command_quote_is_not_coerced(self):
        assert coerce_prose_to_calls('The server banner said "Werkzeug 3.0.1 Python".') == []

    def test_empty_text(self):
        assert coerce_prose_to_calls("") == []


class TestCommandRepair:
    """The commands the small model writes are repaired before they run."""

    def test_a_bare_dash_s_becomes_a_version_scan(self):
        repaired = repair_command("nmap -s -p 127.0.0.1")
        assert "-sV" in repaired
        assert "-Pn" in repaired
        assert "-n" in repaired
        assert "--version-light" in repaired
        assert repaired.endswith("127.0.0.1")

    def test_a_port_flag_without_ports_gets_the_default_list(self):
        repaired = repair_command("nmap -s -p 127.0.0.1")
        assert "-p 22,80,443" in repaired

    def test_a_real_port_specification_is_kept(self):
        repaired = repair_command("nmap -sS -p 80,443 10.0.0.5")
        assert "-sS" in repaired
        assert "-p 80,443" in repaired
        assert "-sV" not in repaired

    def test_a_tool_name_written_as_a_command_becomes_cat(self):
        assert repair_command("read_file -f /etc/passwd") == "cat /etc/passwd"
        assert repair_command("read_file /etc/hosts") == "cat /etc/hosts"

    def test_a_valid_command_is_unchanged(self):
        for command in (
            "curl -sS -i http://127.0.0.1:9000/",
            "ls -la",
            "grep -i admin app.py",
        ):
            assert repair_command(command) == command

    def test_a_copied_placeholder_is_filled_with_the_target(self):
        repaired = repair_command("curl -sS -i <url>/", target="127.0.0.1:9000")
        assert repaired == "curl -sS -i http://127.0.0.1:9000/"

    def test_examples_name_the_real_target(self):
        lines = command_examples("127.0.0.1:9000")
        assert any("nmap" in line and "127.0.0.1" in line for line in lines)
        assert all("<" not in line for line in lines)

    def test_orientation_commands_are_not_evidence(self):
        assert is_trivial_command("pwd")
        assert is_trivial_command("ls -la")
        assert not is_trivial_command("ls /etc")
        assert not is_trivial_command("cat /etc/passwd")

    def test_a_repaired_command_is_what_runs(self):
        from types import SimpleNamespace

        from app.orchestrator.dedup import DedupEngine

        class RecordingExecutor:
            def __init__(self):
                self.commands = []

            def workdir(self, task_id):
                return "."

            async def run(self, command, *, task_id, agent, timeout):
                self.commands.append(command)
                return SimpleNamespace(
                    ok=True,
                    command=command,
                    exit_code=0,
                    stdout="22/tcp open ssh",
                    output_path=None,
                    timed_out=False,
                    cancelled=False,
                )

        recorder = RecordingExecutor()
        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("shell", {"command": "nmap -s -p 127.0.0.1"}),
                    {"choices": [{"message": {"content": "One service answered."}}]},
                ]
            )
        )
        result = asyncio.run(
            loop.run(
                get_agent("VULN"),
                task_id="t-repair",
                objective="scan",
                scope="127.0.0.1:9000",
                executor=recorder,
                dedup=DedupEngine(),
            )
        )

        assert recorder.commands[0].startswith("nmap -sV -Pn -n --version-light -p ")
        assert "22/tcp open ssh" in result.summary

    def test_orientation_only_steps_report_no_evidence(self):
        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("shell", {"command": "pwd"}),
                    {"choices": [{"message": {"content": "Nothing to report."}}]},
                ]
            )
        )
        result = asyncio.run(
            loop.run(get_agent("PEN"), task_id="t-trivial", objective="test")
        )
        assert "Evidence:" not in result.summary


class TestHermesLoop:
    def test_runs_a_tool_and_returns_the_result(self):
        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("shell", {"command": "echo hermes-tool"}),
                    {"choices": [{"message": {"content": "Found one service."}}]},
                ]
            )
        )
        result = asyncio.run(
            loop.run(get_agent("VULN"), task_id="t-hermes", objective="scan the target")
        )
        assert result.tool_calls == 1
        assert "Found one service." in result.summary

    def test_prose_answer_with_command_is_coerced(self):
        loop = HermesLoop(
            transport=make_transport(
                [
                    {"choices": [{"message": {"content": "```bash\necho coerced\n```"}}]},
                    {"choices": [{"message": {"content": "done"}}]},
                ]
            )
        )
        result = asyncio.run(loop.run(get_agent("VULN"), task_id="t-coerce", objective="scan"))
        assert result.tool_calls == 1

    def test_remember_tool_records_a_note(self):
        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("remember", {"note": "port 22 open", "severity": "low"}),
                    {"choices": [{"message": {"content": "noted"}}]},
                ]
            )
        )
        result = asyncio.run(loop.run(get_agent("VULN"), task_id="t-notes", objective="scan"))
        assert "port 22 open" in result.notes

    def test_transport_failure_is_recorded_not_raised(self):
        async def broken(payload):
            raise RuntimeError("model offline")

        loop = HermesLoop(transport=broken)
        result = asyncio.run(loop.run(get_agent("VULN"), task_id="t-fail", objective="scan"))
        assert "model offline" in result.error

    def test_duplicate_command_is_skipped(self, executor, dedup):
        from app.orchestrator.dedup import DedupEngine

        engine = DedupEngine()
        engine.register(
            "echo twice", scope="", task_id="t-dedup", exit_code=0, output_preview="first"
        )

        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("shell", {"command": "echo twice"}),
                    {"choices": [{"message": {"content": "done"}}]},
                ]
            )
        )
        result = asyncio.run(
            loop.run(
                get_agent("VULN"),
                task_id="t-dedup",
                objective="scan",
                executor=executor,
                dedup=engine,
            )
        )
        tool_messages = [m for m in result.messages if m.role == "tool"]
        assert any("SKIPPED" in message.content for message in tool_messages)

    def test_a_duplicate_is_cited_as_reused_evidence(self):
        from app.orchestrator.dedup import DedupEngine

        engine = DedupEngine()
        engine.register(
            "echo twice", scope="", task_id="t-reuse", exit_code=0, output_preview="first"
        )

        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("shell", {"command": "echo twice"}),
                    {"choices": [{"message": {"content": "done"}}]},
                ]
            )
        )
        result = asyncio.run(
            loop.run(
                get_agent("VULN"),
                task_id="t-reuse",
                objective="scan",
                dedup=engine,
            )
        )

        # The step ran nothing new, but the observation is still on the board
        # and the operator's summary says so.
        assert "reused: echo twice" in result.summary


class TestPlanParsing:
    def test_parses_a_json_array(self):
        parsed = parse_plan('[{"agent": "VULN", "objective": "scan"}]')
        assert parsed == [{"agent": "VULN", "objective": "scan"}]

    def test_parses_a_fenced_block(self):
        parsed = parse_plan('```json\n[{"agent": "WEBAPP", "objective": "map"}]\n```')
        assert parsed[0]["agent"] == "WEBAPP"

    def test_unparseable_text_yields_nothing(self):
        assert parse_plan("no plan here") == []


class TestCaptain:
    def test_default_plan_covers_every_specialist(self):
        captain = Captain()
        plan = captain._default_plan()
        assert {step.agent for step in plan.steps} == set(AGENT_NAMES)

    def test_plan_falls_back_when_the_model_is_unusable(self):
        async def broken(payload):
            raise RuntimeError("offline")

        captain = Captain()
        captain.hermes = HermesLoop(transport=broken)
        plan = asyncio.run(captain.plan("do a thing"))
        assert plan.source == "heuristic"
        assert len(plan.steps) == 5

    def test_model_plan_is_used_when_valid(self):
        async def planner(payload):
            return {
                "choices": [
                    {
                        "message": {
                            "content": '[{"agent": "WEBAPP", "objective": "map the app"}]'
                        }
                    }
                ]
            }

        captain = Captain()
        captain.hermes = HermesLoop(transport=planner)
        plan = asyncio.run(captain.plan("map the app"))
        assert plan.source == "model"
        assert plan.steps[0].agent == "WEBAPP"

    def test_unknown_agent_is_reassigned(self):
        async def planner(payload):
            return {
                "choices": [
                    {
                        "message": {
                            "content": '[{"agent": "NOPE", "objective": "test sql injection"}]'
                        }
                    }
                ]
            }

        captain = Captain()
        captain.hermes = HermesLoop(transport=planner)
        plan = asyncio.run(captain.plan("test sql injection"))
        assert plan.steps[0].agent in AGENT_NAMES



class TestCaptainNarration:
    """The Captain explains the plan and reports each step while it runs."""

    def test_each_step_is_narrated_and_the_phase_is_on_the_step(self):
        captain = Captain()
        plan = Plan(
            steps=[PlanStep(id="s1", agent="VULN", objective="scan the target")],
            source="test",
        )

        async def run(spec, **kwargs):
            return LoopResult(agent=spec.name, rounds=1, summary="port 22 is open")

        captain.hermes.run = run
        asyncio.run(captain.dispatch(plan, task_id="t-narrate"))

        assert plan.steps[0].status == "done"
        assert plan.steps[0].summary == "port 22 is open"

        events = captain.bus.history(100)
        narrations = [event.data for event in events if event.type == "captain.say"]
        assert any("working on" in item["text"] for item in narrations)
        assert any("done in" in item["text"] for item in narrations)

        # The UI reads the phase off the step itself, so it must be there.
        step_events = [
            event.data["step"] for event in events if event.type == "plan.step"
        ]
        assert {"start", "end"} <= {step.get("phase") for step in step_events}

    def test_a_wedged_step_is_stopped_and_the_rest_of_the_plan_runs(self):
        base = Captain()
        captain = Captain(
            settings=dataclasses.replace(
                base.settings, step_timeout=0.05, max_parallel_agents=2
            )
        )
        plan = Plan(
            steps=[
                PlanStep(id="s1", agent="VULN", objective="wedged command"),
                PlanStep(id="s2", agent="WEBAPP", objective="quick work"),
            ],
            source="test",
        )

        async def run(spec, **kwargs):
            if spec.name == "VULN":
                await asyncio.sleep(5)
            return LoopResult(agent=spec.name, rounds=1, summary="finished")

        captain.hermes.run = run
        asyncio.run(captain.dispatch(plan, task_id="t-timeout"))

        assert plan.steps[0].status == "timeout"
        assert plan.steps[1].status == "done"

    def test_status_reports_a_live_mission_in_plain_language(self):
        captain = Captain()
        mission = captain._track("t-live", objective="scan", scope="10.0.0.5:80")
        mission["plan"] = Plan(
            steps=[PlanStep(id="s1", agent="VULN", objective="scan", status="running")],
            source="test",
        )
        mission["phase"] = "dispatching"

        state = captain.status("t-live")
        assert state["total"] == 1
        assert state["done"] == 0
        assert "Running now" in state["sentence"]
        assert state["running"][0]["agent"] == "VULN"

    def test_answer_falls_back_to_status_when_the_model_is_unreachable(self):
        captain = Captain()
        mission = captain._track("t-ask", objective="scan", scope="localhost")
        mission["plan"] = Plan(
            steps=[PlanStep(id="s1", agent="VULN", objective="scan", status="running")],
            source="test",
        )
        mission["phase"] = "dispatching"

        reply = asyncio.run(captain.answer("t-ask", "what is running?"))
        assert reply["source"] == "status"
        assert "Running now" in reply["answer"]

    def test_unknown_mission_says_so(self):
        captain = Captain()
        reply = asyncio.run(captain.answer("does-not-exist", "status?"))
        assert reply["answer"] == "I have no mission with that id."

    def test_a_finished_mission_reports_the_time_it_took(self):
        captain = Captain()
        mission = captain._track("t-done", objective="scan", scope="localhost")
        mission["plan"] = Plan(
            steps=[PlanStep(id="s1", agent="VULN", objective="scan", status="done")],
            source="test",
        )
        mission["phase"] = "completed"
        mission["finished"] = mission["started"] + 12.0

        state = captain.status("t-done")
        assert 12.0 <= state["elapsed"] < 13.0
        assert "finished after 12s" in state["sentence"]

    def test_reasoning_is_never_shown_as_an_answer(self):
        async def chatty(payload):
            return {
                "choices": [
                    {
                        "message": {
                            "content": (
                                "Okay, the user is asking what is running right now. "
                                "Let me check the mission state and answer briefly."
                            )
                        }
                    }
                ]
            }

        captain = Captain()
        captain.hermes = HermesLoop(transport=chatty)
        mission = captain._track("t-chatty", objective="scan", scope="localhost")
        mission["plan"] = Plan(
            steps=[PlanStep(id="s1", agent="VULN", objective="scan", status="running")],
            source="test",
        )
        mission["phase"] = "dispatching"

        reply = asyncio.run(captain.answer("t-chatty", "what is running?"))
        assert reply["source"] == "status"
        assert "Running now" in reply["answer"]
        assert "Okay" not in reply["answer"]


class TestAnswerExtraction:
    """The Captain's answer is never the model's reasoning."""

    def test_a_half_finished_tag_does_not_reach_the_operator(self):
        assert strip_thinking("The scan is running.</think") == "The scan is running."

    def test_the_seed_marker_is_stripped(self):
        assert extract_answer("Answer: VULN is enumerating the target.") == (
            "VULN is enumerating the target."
        )

    def test_reasoning_only_reply_extracts_to_nothing(self):
        text = (
            "Okay, the user is asking what I'm doing right now. Let me check the "
            "mission state. I need to answer in three sentences."
        )
        assert extract_answer(text) == ""

    def test_the_answer_after_the_reasoning_is_kept(self):
        text = (
            "Okay, the user wants to know what is running. Let me look at the steps. "
            "Answer: VULN is enumerating the target and has not reported yet."
        )
        assert extract_answer(text) == (
            "VULN is enumerating the target and has not reported yet."
        )

    def test_the_state_recitation_is_cut_from_the_answer(self):
        text = (
            "The VULN step is taking the longest. If it comes back empty, I will "
            "report the findings and then proceed with the rest of the steps. "
            "Step 1 : VULN is working on: Enumerate. Step 2 : WEBAPP is pending. "
            "Step 0 : 0/5 steps complete"
        )
        assert extract_answer(text) == (
            "The VULN step is taking the longest. If it comes back empty, I will "
            "report the findings and then proceed with the rest of the steps."
        )

    def test_a_pure_state_recitation_is_not_an_answer(self):
        assert extract_answer("Step 1 : VULN is working. Step 2 : WEBAPP is pending.") == ""


class TestHermesSpeedControls:
    """The small model is kept inside a budget it can actually meet."""

    def test_the_payload_caps_tokens_and_switches_thinking_off(self):
        settings = Captain().settings
        seen = {}

        async def transport(payload):
            seen.update(payload)
            return {"choices": [{"message": {"content": "done"}}]}

        loop = HermesLoop(settings=settings, transport=transport)
        asyncio.run(loop.run(get_agent("VULN"), task_id="t-budget", objective="scan"))

        assert seen["max_tokens"] == settings.model_max_tokens
        assert seen["stream"] is False
        assert seen["think"] is False

    def test_a_repeated_call_stops_the_specialist_early(self):
        # `remember` is not deduplicated, so the repeat guard is what stops it.
        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("remember", {"note": "same note", "severity": "info"})
                    for _ in range(6)
                ]
            )
        )
        result = asyncio.run(
            loop.run(get_agent("VULN"), task_id="t-loop", objective="scan")
        )
        assert "repeated the same tool call" in result.summary

    def test_a_round_is_seeded_with_the_answer_turn(self):
        seen = {}

        async def transport(payload):
            seen.update(payload)
            return {"choices": [{"message": {"content": "done"}}]}

        loop = HermesLoop(transport=transport)
        asyncio.run(loop.run(get_agent("VULN"), task_id="t-seed", objective="scan"))

        assert seen["messages"][-1] == {"role": "assistant", "content": TOOL_SEED}

    def test_a_round_of_duplicates_stops_the_specialist(self, executor, dedup):
        from app.orchestrator.dedup import DedupEngine

        engine = DedupEngine()
        engine.register(
            "echo twice",
            scope="",
            task_id="t-dup-round",
            exit_code=0,
            output_preview="first",
        )

        loop = HermesLoop(
            transport=make_transport(
                [tool_response("shell", {"command": "echo twice"}) for _ in range(4)]
            )
        )
        result = asyncio.run(
            loop.run(
                get_agent("VULN"),
                task_id="t-dup-round",
                objective="scan",
                executor=executor,
                dedup=engine,
            )
        )

        # The duplicate warning gets one chance to change tack, then the step
        # ends; four identical rounds would have been four model calls.
        assert result.tool_calls == 2
        assert "already on the board" in result.summary


    def test_planning_deadline_falls_back_without_delaying_the_mission(self):
        async def slow(payload):
            await asyncio.sleep(5)
            return {
                "choices": [
                    {"message": {"content": '[{"agent": "VULN", "objective": "late"}]'}}
                ]
            }

        captain = Captain(
            settings=dataclasses.replace(Captain().settings, plan_timeout=0.05)
        )
        captain.hermes = HermesLoop(settings=captain.settings, transport=slow)

        plan = asyncio.run(captain.plan("scan the target"))
        assert plan.source == "heuristic"
        assert len(plan.steps) == 5


class TestProseIsNotAReport:
    """A chatty answer is nudged into work, and evidence beats monologue."""

    def test_a_chatty_first_answer_is_nudged_into_a_tool_call(self):
        loop = HermesLoop(
            transport=make_transport(
                [
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "Okay, let me think about how to approach this target."
                                }
                            }
                        ]
                    },
                    tool_response("shell", {"command": "echo nudge-worked"}),
                    {
                        "choices": [
                            {"message": {"content": "The echo command printed its argument."}}
                        ]
                    },
                ]
            )
        )
        result = asyncio.run(
            loop.run(get_agent("VULN"), task_id="t-nudge", objective="scan")
        )
        assert result.tool_calls == 1
        assert "echo nudge-worked" in result.summary

    def test_summary_reports_evidence_not_monologue(self):
        loop = HermesLoop(
            transport=make_transport(
                [
                    tool_response("shell", {"command": "echo evidence-line"}),
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": "Okay, so the command ran and it seems fine."
                                }
                            }
                        ]
                    },
                ]
            )
        )
        result = asyncio.run(
            loop.run(get_agent("VULN"), task_id="t-evidence", objective="scan")
        )
        assert "Evidence:" in result.summary
        assert "echo evidence-line" in result.summary
        assert not result.summary.startswith("Okay")

