"""Tests for the Hermes loop and the Captain."""

from __future__ import annotations

import asyncio
import json

from app.orchestrator.agents import AGENT_NAMES, get_agent, specialists
from app.orchestrator.captain import Captain, parse_plan
from app.orchestrator.hermes import HermesLoop, coerce_prose_to_calls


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

    def test_empty_text(self):
        assert coerce_prose_to_calls("") == []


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
        engine.register("echo twice", scope="", exit_code=0, output_preview="first")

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
        assert "SKIPPED" in result.messages[-1].content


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

