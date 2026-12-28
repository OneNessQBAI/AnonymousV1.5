"""The console desk and the zip downloads.

The Captain's chat box is open for the whole engagement, so the file desk
is too: the operator can hand a file over and take one back before the
first mission and after the last one.  The zip download exists because a
mission produces a file per command and nobody wants to pull them one at a
time.
"""

from __future__ import annotations

import io
import zipfile


class TestConsoleDesk:
    """The platform's own working directory."""

    def test_the_desk_is_empty_at_the_start(self, client):
        response = client.get("/api/desk")
        assert response.status_code == 200
        body = response.json()
        assert body["count"] == 0
        assert body["files"] == []

    def test_a_file_can_be_put_on_the_desk(self, client):
        response = client.post(
            "/api/desk",
            files={"file": ("wordlist.txt", b"admin\nroot\n", "text/plain")},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["file"]["name"] == "uploads/wordlist.txt"
        assert body["file"]["size"] == len(b"admin\nroot\n")
        assert body["files"], "the uploaded file was not listed"

    def test_the_desk_file_can_be_downloaded(self, client):
        client.post(
            "/api/desk",
            files={"file": ("wordlist.txt", b"admin\nroot\n", "text/plain")},
        )
        response = client.get("/api/desk/files/uploads/wordlist.txt")
        assert response.status_code == 200
        assert response.content == b"admin\nroot\n"

    def test_an_unknown_desk_file_is_refused(self, client):
        response = client.get("/api/desk/files/nothing-here.txt")
        assert response.status_code == 404

    def test_the_desk_cannot_be_walked_out_of(self, client):
        # The name is encoded, so the client does not normalise it away
        # before it reaches the server.
        response = client.get("/api/desk/files/..%2f..%2fetc%2fpasswd")
        assert response.status_code == 404

    def test_the_desk_resolver_refuses_to_leave_the_desk(self):
        from app.orchestrator.captain import get_captain

        captain = get_captain()
        assert captain.desk_file_path("../../etc/passwd") is None
        assert captain.desk_file_path("/etc/passwd") is None
        assert captain.desk_file_path("") is None

    def test_the_desk_comes_back_as_a_zip(self, client):
        client.post(
            "/api/desk",
            files={"file": ("wordlist.txt", b"admin\nroot\n", "text/plain")},
        )
        response = client.get("/api/desk/files.zip")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            assert "uploads/wordlist.txt" in names
            assert archive.read("uploads/wordlist.txt") == b"admin\nroot\n"


class TestMissionZip:
    """A mission's files as one archive."""

    def _make_task(self, client) -> str:
        response = client.post("/api/chat", json={"message": "enumerate the target"})
        assert response.status_code == 200
        return response.json()["task_id"]

    def test_a_mission_that_produced_nothing_still_answers(self, client):
        task_id = self._make_task(client)
        response = client.get(f"/api/tasks/{task_id}/files.zip")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert archive.namelist() == []

    def test_a_missions_files_are_in_the_archive(self, client):
        task_id = self._make_task(client)
        client.post(
            f"/api/tasks/{task_id}/files",
            files={"file": ("notes.txt", b"evidence", "text/plain")},
        )
        response = client.get(f"/api/tasks/{task_id}/files.zip")
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert "uploads/notes.txt" in archive.namelist()
            assert archive.read("uploads/notes.txt") == b"evidence"

    def test_an_unknown_mission_has_no_archive(self, client):
        response = client.get("/api/tasks/does-not-exist/files.zip")
        assert response.status_code == 404


class TestCaptainConsole:
    """The Captain answers with no mission running."""

    def test_the_captain_answers_without_a_mission(self, client):
        response = client.post("/api/chat/ask", json={"message": "what can you do?"})
        assert response.status_code == 200
        body = response.json()
        assert body["answer"], "the Captain said nothing"
        assert body["phase"] == "console"
        assert body["task_id"] is None

    def test_the_conversation_is_kept(self, client):
        client.post("/api/chat/ask", json={"message": "first question"})
        response = client.post("/api/chat/ask", json={"message": "second question"})
        assert response.status_code == 200
        body = response.json()
        history = body.get("history") or []
        assert history, "the conversation was forgotten"
        assert any(entry["content"] == "first question" for entry in history)
