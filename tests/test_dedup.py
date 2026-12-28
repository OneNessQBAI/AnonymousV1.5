"""Tests for the deduplication engine."""

from __future__ import annotations

from app.orchestrator.dedup import dedup_key, normalize_command


class TestNormalize:
    def test_collapses_whitespace(self):
        assert normalize_command("nmap   -sV\ttarget") == "nmap -sV target"

    def test_strips_quotes(self):
        assert normalize_command('curl "https://example.com"') == "curl https://example.com"

    def test_sorts_short_flag_clusters(self):
        assert normalize_command("nmap -vss target") == normalize_command("nmap -ssv target")

    def test_case_sensitive_clusters_are_distinct(self):
        assert normalize_command("nmap -sV target") != normalize_command("nmap -Vs target")

    def test_strips_volatile_output_paths(self):
        first = normalize_command("nmap -o /tmp/one.txt target")
        second = normalize_command("nmap -o /tmp/two.txt target")
        assert first == second

    def test_strips_timestamps(self):
        first = normalize_command("curl https://example.com/1700000000")
        second = normalize_command("curl https://example.com/1800000000")
        assert first == second

    def test_distinct_commands_stay_distinct(self):
        assert normalize_command("nmap -sV target") != normalize_command("nmap -sS target")

    def test_empty_command(self):
        assert normalize_command("   ") == ""


class TestKeys:
    def test_key_is_stable(self):
        assert dedup_key("nmap -sV target", "host:80") == dedup_key("nmap  -sV target", "host:80")

    def test_scope_separates_targets(self):
        assert dedup_key("nmap target", "host:80") != dedup_key("nmap target", "host:443")

    def test_key_is_hex_sha256(self):
        key = dedup_key("nmap target")
        assert len(key) == 64
        assert all(char in "0123456789abcdef" for char in key)


class TestRegistry:
    def test_first_execution_is_not_a_duplicate(self, dedup):
        decision = dedup.lookup("nmap -sV target", "host:80")
        assert decision.duplicate is False

    def test_second_execution_is_a_duplicate(self, dedup):
        dedup.register("nmap -sV target", scope="host:80", exit_code=0, output_preview="ok")
        decision = dedup.lookup("nmap -sV target", "host:80")
        assert decision.duplicate is True
        assert decision.cached_output == "ok"

    def test_different_scope_is_not_a_duplicate(self, dedup):
        dedup.register("nmap -sV target", scope="host:80", exit_code=0)
        assert dedup.lookup("nmap -sV target", "host:443").duplicate is False

    def test_a_new_mission_reruns_the_command(self, dedup):
        """The same command in a later mission is a new observation.

        Missions are separate engagements: the target may have changed
        between them, so a cached answer from the previous mission must not
        be reported as this mission's evidence.
        """

        dedup.register(
            "nmap -sV target", scope="host:80", task_id="mission-one", exit_code=0
        )
        decision = dedup.lookup("nmap -sV target", "host:80", task_id="mission-two")
        assert decision.duplicate is False

    def test_the_same_mission_reuses_the_observation(self, dedup):
        dedup.register(
            "nmap -sV target", scope="host:80", task_id="mission-one", exit_code=0
        )
        decision = dedup.lookup("nmap -sV target", "host:80", task_id="mission-one")
        assert decision.duplicate is True

    def test_mutation_is_detected(self, dedup):
        assert dedup.is_mutation("nmap -sV target", "nmap -sV -T4 target") is True

    def test_volatile_change_is_not_a_mutation(self, dedup):
        assert dedup.is_mutation("nmap -o a.txt target", "nmap -o b.txt target") is False

    def test_locks_are_per_scope(self, dedup):
        first = dedup.lock_for("host:80")
        second = dedup.lock_for("host:443")
        third = dedup.lock_for("host:80")
        assert first is third
        assert first is not second

    def test_duplicate_note_is_recorded(self, dedup):
        operation = dedup.register("nmap target", scope="host:80", exit_code=0)
        note = dedup.note_duplicate("nmap target", "host:80", operation.id)
        assert note.status == "skipped"
        assert note.duplicate_of == operation.id
