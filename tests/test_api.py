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
        # The PWA reads the mission engine and the command budget from here.
        assert body["mission_mode"] in {"salvo", "hermes"}
        assert body["mission_command_budget"] >= 1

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


class TestWeb:
    def test_the_pwa_is_served(self, client):
        response = client.get("/")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]

    def test_unknown_paths_fall_back_to_the_pwa(self, client):
        response = client.get("/some/client/route")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]


class TestVmScreen:
    def test_vnc_status_is_reported(self, client):
        response = client.get("/api/vnc")
        assert response.status_code == 200
        body = response.json()
        assert body["url"] == "/vnc/vnc.html"
        assert body["proxy"] == "/api/vnc/ws"
        assert isinstance(body["available"], bool)
        assert isinstance(body["server"], bool)


class TestTranscript:
    def test_transcript_lists_every_command_and_its_output(self, client):
        from app.db import Task, session_scope

        with session_scope() as session:
            task = Task(objective="transcript", title="transcript")
            session.add(task)
            session.commit()
            session.refresh(task)
            task_id = task.id

        client.post(
            "/api/commands",
            json={"command": f"{ECHO} transcript-here", "task_id": task_id},
        )
        response = client.get(f"/api/tasks/{task_id}/transcript")
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert "transcript-here" in body["commands"][0]["output"]

    def test_transcript_paginates(self, client):
        from app.db import Task, session_scope

        with session_scope() as session:
            task = Task(objective="paging", title="paging")
            session.add(task)
            session.commit()
            session.refresh(task)
            task_id = task.id

        for index in range(3):
            client.post(
                "/api/commands",
                json={"command": f"{ECHO} page-{index}", "task_id": task_id},
            )

        first = client.get(f"/api/tasks/{task_id}/transcript?limit=2").json()
        assert first["total"] == 3
        assert first["count"] == 2
        assert first["offset"] == 0

        second = client.get(
            f"/api/tasks/{task_id}/transcript?limit=2&offset=2"
        ).json()
        assert second["count"] == 1
        assert second["offset"] == 2
        assert "page-2" in second["commands"][0]["output"]

    def test_transcript_unknown_task_is_404(self, client):
        response = client.get("/api/tasks/does-not-exist/transcript")
        assert response.status_code == 404


class TestCaptainConversation:
    """The Captain reports and answers while the mission runs."""

    @staticmethod
    def _mission(client) -> str:
        created = client.post(
            "/api/chat",
            json={"message": "Enumerate the target and report findings", "target": "10.0.0.9:80"},
        )
        assert created.status_code == 200
        return created.json()["task_id"]

    def test_status_speaks_in_plain_language(self, client):
        task_id = self._mission(client)
        response = client.get(f"/api/chat/tasks/{task_id}/status")
        assert response.status_code == 200
        body = response.json()
        assert body["task_id"] == task_id
        assert body["sentence"]
        assert isinstance(body["steps"], list)

    def test_status_unknown_task_is_404(self, client):
        assert client.get("/api/chat/tasks/does-not-exist/status").status_code == 404

    def test_ask_answers_from_the_model_when_it_is_reachable(self, client):
        from app.orchestrator.captain import get_captain
        from app.orchestrator.hermes import HermesLoop

        task_id = self._mission(client)

        async def transport(payload):
            return {
                "choices": [
                    {"message": {"content": "VULN is enumerating the target now."}}
                ]
            }

        captain = get_captain()
        original = captain.hermes
        captain.hermes = HermesLoop(transport=transport)
        try:
            response = client.post(
                f"/api/chat/tasks/{task_id}/ask",
                json={"message": "What are you doing right now?"},
            )
        finally:
            captain.hermes = original

        assert response.status_code == 200
        body = response.json()
        assert body["source"] == "model"
        assert "enumerating" in body["answer"]

    def test_ask_unknown_task_is_404(self, client):
        response = client.post(
            "/api/chat/tasks/does-not-exist/ask", json={"message": "status?"}
        )
        assert response.status_code == 404


class TestMissionControl:
    """STOP OP and the file desk."""

    @staticmethod
    def _mission(client) -> str:
        created = client.post(
            "/api/chat",
            json={"message": "Enumerate the target", "target": "10.0.0.9:80"},
        )
        assert created.status_code == 200
        return created.json()["task_id"]

    def test_stop_op_stops_the_mission(self, client):
        task_id = self._mission(client)
        response = client.post(f"/api/tasks/{task_id}/stop")
        assert response.status_code == 200
        body = response.json()
        assert body["stopped"] is True
        assert body["task_id"] == task_id

    def test_stop_op_is_idempotent(self, client):
        task_id = self._mission(client)
        client.post(f"/api/tasks/{task_id}/stop")
        again = client.post(f"/api/tasks/{task_id}/stop").json()
        assert again["already_stopped"] is True

    def test_resume_clears_the_stop(self, client):
        task_id = self._mission(client)
        client.post(f"/api/tasks/{task_id}/stop")
        response = client.post(f"/api/tasks/{task_id}/resume")
        assert response.status_code == 200
        assert response.json()["stopped"] is False

    def test_stop_on_an_unknown_task_is_404(self, client):
        assert client.post("/api/tasks/does-not-exist/stop").status_code == 404

    def test_resume_on_an_unknown_task_is_404(self, client):
        assert client.post("/api/tasks/does-not-exist/resume").status_code == 404

    def test_the_file_desk_lists_the_mission_files(self, client):
        task_id = self._mission(client)
        response = client.get(f"/api/tasks/{task_id}/files")
        assert response.status_code == 200
        body = response.json()
        assert body["task_id"] == task_id
        assert isinstance(body["files"], list)

    def test_an_upload_lands_in_the_working_directory(self, client):
        task_id = self._mission(client)
        response = client.post(
            f"/api/tasks/{task_id}/files",
            files={"file": ("wordlist.txt", b"admin\nroot\n", "text/plain")},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["file"]["name"] == "uploads/wordlist.txt"
        assert body["file"]["size"] == len(b"admin\nroot\n")

        listed = client.get(f"/api/tasks/{task_id}/files").json()
        assert any(
            entry["name"] == "uploads/wordlist.txt" for entry in listed["files"]
        )

    def test_an_upload_can_be_pulled_back(self, client):
        task_id = self._mission(client)
        client.post(
            f"/api/tasks/{task_id}/files",
            files={"file": ("evidence.txt", b"payload", "text/plain")},
        )
        download = client.get(f"/api/tasks/{task_id}/files/uploads/evidence.txt")
        assert download.status_code == 200
        assert download.content == b"payload"

    def test_the_file_desk_refuses_to_leave_the_work_directory(self, client):
        task_id = self._mission(client)
        # A file that really exists, one level above the mission's working
        # directory.  A desk that could walk out of the work directory would
        # hand this back; a desk that cannot, refuses it.
        from app.config import get_settings
        from app.executor import get_executor

        workdir = get_executor().workdir(task_id)
        outside = workdir.parent / "outside-secret.txt"
        outside.write_text("classified", encoding="utf-8")
        assert get_settings().work_root.exists()

        response = client.get(f"/api/tasks/{task_id}/files/%2e%2e%2foutside-secret.txt")
        assert response.status_code == 404
        assert "classified" not in response.text

    def test_the_file_desk_on_an_unknown_task_is_404(self, client):
        assert client.get("/api/tasks/does-not-exist/files").status_code == 404

