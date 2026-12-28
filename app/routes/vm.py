"""The VM screen's windows.

The screen is painted by the container's X server.  These routes say what is
on it, put the windows back when they have been withdrawn, and restart the
whole display when it needs more than that.  These are what the buttons on
the VM screen call.

A window is withdrawn when the window manager and the applications start at
the same moment: the manager misses the window, never manages it, and never
draws it.  The display is then perfectly alive and perfectly black.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from typing import Any

from fastapi import APIRouter

from ..config import get_settings
from ..vm.screen import describe, restore
from ..vm.x11 import X11Error

router = APIRouter(tags=["vm"])


def _display() -> str:
    """The X display the VM screen is drawn on."""

    return get_settings().vm_display


@router.get("/api/vm/screen")
async def vm_screen() -> dict[str, Any]:
    """What is on the VM screen right now."""

    try:
        return await asyncio.to_thread(describe, _display())
    except X11Error as exc:
        return {
            "display": _display(),
            "window_manager": False,
            "windows": [],
            "visible": 0,
            "iconic": 0,
            "error": str(exc),
        }


@router.post("/api/vm/reset")
async def vm_reset() -> dict[str, Any]:
    """Put the windows back on the screen.

    This maps the windows that are not being drawn and asks the window
    manager to show the ones it has iconified.  It is the repair the reset
    button on the VM screen calls, and it is safe to call at any time.
    """

    try:
        result = await asyncio.to_thread(restore, _display())
    except X11Error as exc:
        return {"restored": [], "failed": [], "error": str(exc)}
    return result


@router.post("/api/vm/restart")
async def vm_restart() -> dict[str, Any]:
    """Restart the VM screen.

    Putting a window back is enough when the display is healthy and a
    window was merely withdrawn.  It is not enough when the display itself
    is in a bad state: the X server is wedged, the VNC server has died or
    the window manager is running but not drawing.  Then the screen is
    rebuilt from scratch.

    The rebuild is done by the container's own entrypoint, because that is
    the one place that knows how the display is put together.  The route
    only asks for it and reports what happened.
    """

    settings = get_settings()
    script = settings.vm_entrypoint
    if not script or not os.path.exists(script):
        return {
            "restarted": False,
            "error": (
                "the display cannot be restarted from here: the container's "
                f"entrypoint is not at {script or '(unset)'}"
            ),
        }

    # The restart kills and restarts the X server, the VNC server, the
    # window manager and the terminals, so it is given time to come back.
    try:
        finished = await asyncio.to_thread(
            _run_restart, script, settings.vm_display
        )
    except Exception as exc:  # pragma: no cover - the restart is best effort
        return {"restarted": False, "error": str(exc)}
    return finished


def _run_restart(script: str, display: str) -> dict[str, Any]:
    """Ask the entrypoint to rebuild the display."""

    environment = dict(os.environ)
    environment["VNC_DISPLAY"] = display
    environment.setdefault("WORK_ROOT", environment.get("WORK_ROOT", "/work"))

    try:
        finished = subprocess.run(  # noqa: S603 - the script path is configured
            [script, "restart-display"],
            capture_output=True,
            text=True,
            timeout=180,
            env=environment,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "restarted": False,
            "error": "the display did not come back within the restart budget",
        }
    except OSError as exc:
        return {"restarted": False, "error": str(exc)}

    if finished.returncode != 0:
        return {
            "restarted": False,
            "error": (finished.stderr or finished.stdout or "the restart failed").strip()[-400:],
            "output": (finished.stdout or "").strip()[-2000:],
        }

    # The rebuild is only useful if the screen came back, so the display is
    # asked about itself and the answer is reported with the restart.
    result: dict[str, Any] = {
        "restarted": True,
        "output": (finished.stdout or "").strip()[-2000:],
    }
    try:
        state = describe(display)
    except X11Error as exc:
        result["error"] = f"the display was restarted but does not answer: {exc}"
        return result
    result["visible"] = state.get("visible", 0)
    result["windows"] = len(state.get("windows", []))
    result["window_manager"] = state.get("window_manager", False)
    return result


@router.get("/api/vm/tools")
async def vm_tools() -> dict[str, Any]:
    """What the screen's repair needs on this host.

    The restart needs the display's own tools, and a platform that is not
    in a container does not have them.  Saying so is better than failing
    with a message the operator cannot act on.
    """

    return {
        "entrypoint": get_settings().vm_entrypoint,
        "have_xdpyinfo": shutil.which("xdpyinfo") is not None,
        "have_xvfb": shutil.which("Xvfb") is not None,
        "have_x11vnc": shutil.which("x11vnc") is not None,
        "have_openbox": shutil.which("openbox") is not None,
    }
