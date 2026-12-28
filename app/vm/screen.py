"""The VM screen's windows.

The container runs a window manager on the display, and the window manager
keeps a list of the windows it is looking after.  When it starts at the same
moment as the applications it can leave every one of them in the iconic
state: the windows are then withdrawn, nothing is painted, and the browser
is left looking at a black screen even though the display is perfectly
alive.

The functions here read that list and put the windows back, which is what
the reset button on the VM screen calls.  They work with or without a window
manager: with one the windows are the ones it holds, and without one there
is no list at all, so the windows are the root's children.
"""

from __future__ import annotations

import time
from typing import Any

from .x11 import ICONIC, NORMAL, VIEWABLE, Display, X11Error

_STATES = {0: "withdrawn", 1: "normal", 3: "iconic"}
_MAP_STATES = {0: "unmapped", 1: "unviewable", 2: "viewable"}


def _state_name(state: int) -> str:
    return _STATES.get(state, "unknown")


def _map_state_name(state: int) -> str:
    return _MAP_STATES.get(state, "unknown")


def _windows(connection: Display) -> list[int]:
    """The windows that could be on the screen.

    A window manager keeps the windows it is looking after in a list on the
    root window.  Without one there is no such list, and the windows are
    simply the root's children.
    """

    managed = connection.client_list()
    if managed:
        return managed
    found = []
    for window in connection.children(connection.root):
        try:
            _, override = connection.window_attributes(window)
        except X11Error:
            continue
        # A window that asks to ignore the window manager is a menu or a
        # tooltip; it is never the thing the operator is waiting for.
        if not override:
            found.append(window)
    return found


def describe(display: str | None = None) -> dict[str, Any]:
    """The windows on the display, and their state."""

    with Display(display) as connection:
        windows = []
        for window in _windows(connection):
            state = connection.window_state(window)
            try:
                map_state = connection.map_state(window)
            except X11Error:
                map_state = 0
            windows.append(
                {
                    "id": hex(window),
                    "name": connection.window_name(window),
                    "class": connection.window_class(window),
                    "state": _state_name(state),
                    "map_state": _map_state_name(map_state),
                    "visible": map_state == VIEWABLE,
                }
            )
        return {
            "display": connection.display,
            "window_manager": connection.has_window_manager(),
            "windows": windows,
            "visible": sum(1 for w in windows if w["visible"]),
            "iconic": sum(1 for w in windows if w["state"] == "iconic"),
        }


def restore(
    display: str | None = None, attempts: int = 5, delay: float = 0.4
) -> dict[str, Any]:
    """Bring every window back into view.

    An iconic window is shown again by asking the window manager to
    activate it with the source indication of a pager, which is what tells
    the manager that an iconic window is meant to be shown rather than
    merely focused.  A window that nothing is managing is mapped directly,
    because there is no manager to ask.

    The work is repeated a few times: a terminal that has only just been
    started may not have mapped its window yet, and a window manager needs a
    moment to act on a request.
    """

    with Display(display) as connection:
        managed = connection.has_window_manager()
        restored: list[str] = []
        failed: list[str] = []
        for _ in range(max(1, attempts)):
            pending = False
            for window in _windows(connection):
                name = connection.window_name(window) or hex(window)
                try:
                    state = connection.window_state(window)
                    map_state = connection.map_state(window)
                except X11Error:
                    failed.append(name)
                    continue
                try:
                    if state == ICONIC and managed:
                        connection.activate(window)
                    elif map_state != VIEWABLE:
                        connection.map_window(window)
                    else:
                        continue
                except X11Error:
                    failed.append(name)
                    continue
                restored.append(name)
                pending = True
            if not pending:
                break
            time.sleep(delay)
        return {
            "restored": sorted(set(restored)),
            "failed": sorted(set(failed)),
            "window_manager": managed,
        }
