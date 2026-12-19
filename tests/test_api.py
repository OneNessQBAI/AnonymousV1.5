"""Tests for the HTTP API."""

from __future__ import annotations

import os

IS_WINDOWS = os.name == "nt"
ECHO = "echo"


class TestHealth:
    def test_health(self, client):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_status_reports_tool_count(self, client):
        response = client.get("/api/status")
        assert response.status_code == 200
        body = response.json()
        assert body["tools"] >= 160
        assert len(body["agents"]) == 5

    def test_agents_roster(self, client):
        response = client.get("/api/agents")
        assert response.status_code == 200
        body = response.json()
        assert body["captain"]["name"] == "CAPTAIN"
        assert [a["name"] for a in body["specialists"]] == [
            "VULN",
            "EXPLOIT",
            "PEN",
            "CODING",
            "WEBAPP",
        ]

    def test_tool_manifest_is_served(self, client):
        response = client.get("/api/tools")
        assert response.status_code == 200
        body = response.json()
        assert body["count"] >= 160
        assert {"category", "name", "binary", "description", "example"} <= set(
            body["tools"][0]
        )


class TestTargets:
    def test_create_and_list(self, client):
        created = client.post("/api/targets", json={"host": "10.0.0.1", "port": 443})
        assert created.status_code == 200
        body = created.json()
        assert body["target"]["scope"] == "10.0.0.1:443"
        assert body["authorization"]["badge"].startswith("AUTHZ-")

        listed = client.get("/api/targets")
        assert listed.json()["count"] == 1

    def test_unknown_target_is_404(self, client):
        assert client.get("/api/targets/does-not-exist").status_code == 404

    def test_delete(self, client):
        created = client.post("/api/targets", json={"host": "10.0.0.2"}).json()
        assert client.delete(f"/api/targets/{created['target']['id']}").status_code == 200
        assert client.get("/api/targets").json()["count"] == 0


class TestCommands:
    def test_runs_a_command(self, client):
        response = client.post("/api/commands", json={"command": f"{ECHO} api-command"})
        assert response.status_code == 200
        body = response.json()
        assert "api-command" in body["stdout"]
        assert body["duplicate"] is False

    def test_duplicate_is_skipped(self, client):
        client.post("/api/commands", json={"command": f"{ECHO} dup-command"})
        second = client.post("/api/commands", json={"command": f"{ECHO} dup-command"}).json()
        assert second["duplicate"] is True
        assert second["status"] == "skipped"

    def test_force_bypasses_dedup(self, client):
        client.post("/api/commands", json={"command": f"{ECHO} forced-command"})
        forced = client.post(
            "/api/commands", json={"command": f"{ECHO} forced-command", "force": True}
        ).json()
        assert forced["duplicate"] is False

    def test_mutated_command_runs(self, client):
        client.post("/api/commands", json={"command": f"{ECHO} mutated"})
        mutated = client.post("/api/commands", json={"command": f"{ECHO} mutated --now"}).json()
        assert mutated["duplicate"] is False

    def test_command_history(self, client):
        client.post("/api/commands", json={"command": f"{ECHO} history"})
        response = client.get("/api/commands")
        assert response.status_code == 200
        assert response.json()["count"] >= 1

    def test_operations_are_registered(self, client):
        client.post("/api/commands", json={"command": f"{ECHO} registered"})
        response = client.get("/api/commands/operations")
        assert response.status_code == 200
        assert response.json()["count"] >= 1


class TestChat:
    def test_chat_creates_a_task(self, client):
        response = client.post(
            "/api/chat",
            json={
                "message": "Enumerate the target and report findings",
                "target": "10.0.0.5:80",
                "justification": "engagement window",
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "running"
        assert body["badge"].startswith("AUTHZ-")

        task = client.get(f"/api/tasks/{body['task_id']}")
        assert task.status_code == 200
        assert task.json()["objective"].startswith("Enumerate")


class TestDownload:
    def test_apk_info_reports_build_state(self, client):
        response = client.get("/download/apk/info")
        assert response.status_code == 200
        assert "built" in response.json()

    def test_assetlinks_is_served(self, client):
        response = client.get("/.well-known/assetlinks.json")
        assert response.status_code in (200, 503)
        assert isinstance(response.json(), list)

    def test_twa_manifest(self, client):
        response = client.get("/download/manifest.json")
        assert response.status_code == 200
        assert response.json()["launcherName"] == "ANON15"
