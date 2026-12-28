"""Tests for the VM screen's window repair.

The screen is painted by an X server inside the container.  A window is
withdrawn when the window manager and the applications start at the same
moment, and the display is then alive and black.  These tests cover the
route that reports the screen and the route that puts the windows back.
"""

from __future__ import annotations


class TestVmScreen:
    def test_screen_reports_the_windows(self, client, monkeypatch):
        from app.routes import vm

        def fake_describe(display=None):
            return {
                "display": display or ":1",
                "window_manager": True,
                "windows": [
                    {
                        "id": "0x1",
                        "name": "anon15 mission feed",
                        "class": "XTerm",
                        "state": "iconic",
                        "map_state": "unviewable",
                        "visible": False,
                    }
                ],
                "visible": 0,
                "iconic": 1,
            }

        monkeypatch.setattr(vm, "describe", fake_describe)
        response = client.get("/api/vm/screen")
        assert response.status_code == 200
        body = response.json()
        assert body["window_manager"] is True
        assert body["iconic"] == 1
        assert body["visible"] == 0
        assert body["windows"][0]["state"] == "iconic"

    def test_reset_puts_the_windows_back(self, client, monkeypatch):
        from app.routes import vm

        calls: list[str | None] = []

        def fake_restore(display=None):
            calls.append(display)
            return {
                "restored": ["anon15 mission feed"],
                "failed": [],
                "window_manager": True,
            }

        monkeypatch.setattr(vm, "restore", fake_restore)
        response = client.post("/api/vm/reset")
        assert response.status_code == 200
        body = response.json()
        assert body["restored"] == ["anon15 mission feed"]
        assert body["failed"] == []
        assert calls, "the repair was never called"

    def test_a_missing_display_is_reported(self, client, monkeypatch):
        from app.config import reload_settings

        # The test host has no X server, so the answer must say so rather
        # than raise.
        monkeypatch.setenv("VM_DISPLAY", ":99")
        reload_settings()
        response = client.get("/api/vm/screen")
        assert response.status_code == 200
        body = response.json()
        assert body["windows"] == []
        assert body["error"]

    def test_a_missing_display_is_reported_by_the_reset(self, client, monkeypatch):
        from app.config import reload_settings

        monkeypatch.setenv("VM_DISPLAY", ":99")
        reload_settings()
        response = client.post("/api/vm/reset")
        assert response.status_code == 200
        body = response.json()
        assert body["restored"] == []
        assert body["error"]


class TestVmRestart:
    """The restart button on the VM screen."""

    def test_the_restart_is_asked_of_the_entrypoint(self, client, monkeypatch, tmp_path):
        from app.config import reload_settings
        from app.routes import vm

        calls: list[list[str]] = []

        class Finished:
            returncode = 0
            stdout = "the vm display has been restarted"
            stderr = ""

        def fake_run(command, **kwargs):
            calls.append(list(command))
            return Finished()

        entrypoint = tmp_path / "anon15-entrypoint"
        entrypoint.write_text("#!/bin/sh\n", encoding="utf-8")

        monkeypatch.setattr(vm.subprocess, "run", fake_run, raising=False)
        monkeypatch.setenv("VM_ENTRYPOINT", str(entrypoint))
        reload_settings()

        response = client.post("/api/vm/restart")
        assert response.status_code == 200
        body = response.json()
        assert body["restarted"] is True
        assert calls, "the entrypoint was never asked to restart the display"
        assert calls[0][1] == "restart-display"

    def test_a_missing_entrypoint_is_reported(self, client, monkeypatch):
        from app.config import reload_settings

        monkeypatch.setenv("VM_ENTRYPOINT", "/nonexistent/anon15-entrypoint")
        reload_settings()
        response = client.post("/api/vm/restart")
        assert response.status_code == 200
        body = response.json()
        assert body["restarted"] is False
        assert body["error"]

    def test_a_failed_restart_is_reported(self, client, monkeypatch, tmp_path):
        from app.config import reload_settings
        from app.routes import vm

        class Finished:
            returncode = 1
            stdout = ""
            stderr = "the display did not come up"

        entrypoint = tmp_path / "anon15-entrypoint"
        entrypoint.write_text("#!/bin/sh\n", encoding="utf-8")

        monkeypatch.setattr(
            vm.subprocess, "run", lambda command, **kwargs: Finished(), raising=False
        )
        monkeypatch.setenv("VM_ENTRYPOINT", str(entrypoint))
        reload_settings()
        response = client.post("/api/vm/restart")
        assert response.status_code == 200
        body = response.json()
        assert body["restarted"] is False
        assert "did not come up" in body["error"]


class TestWindowSelection:
    """The windows that could be on the screen."""

    def test_the_managed_windows_are_used_when_there_are_any(self):
        from app.vm import screen

        class Managed:
            def client_list(self):
                return [11, 12]

            def children(self, window):  # pragma: no cover - not reached
                raise AssertionError("the root was asked for its children")

        assert screen._windows(Managed()) == [11, 12]

    def test_without_a_manager_the_root_children_are_used(self):
        from app.vm import screen

        class Unmanaged:
            root = 1

            def client_list(self):
                return []

            def children(self, window):
                return [21, 22, 23]

            def window_attributes(self, window):
                # The third window ignores the window manager: it is a menu.
                return 2, window == 23

        assert screen._windows(Unmanaged()) == [21, 22]
