"""Repair the browser viewer that serves the VM screen.

The viewer is noVNC.  It binds its context menu handler to the canvas, so
the browser's own menu is blocked when the pointer is over the picture, but
not when it is over the rest of the viewer: the control bar and the empty
area around the picture still open the browser's menu, which then covers the
screen the operator is working on.

The same handler is the only place a right click is noticed.  A browser that
reports the context menu without a mousedown - a trackpad, a touch screen -
sends nothing to the machine, so the right click never reaches it and the
machine's own menu never opens.

The patch below gives the viewer a context menu handler of its own on the
document, and sends the right click to the machine when the browser did not
report a press of its own.

The repair is applied when the container starts.  It is idempotent, and it
is a repair rather than a build step: a viewer that is not the one that is
expected is left alone and the reason is written to the log, because a
missing repair must not stop the platform from starting.
"""

from __future__ import annotations

import os
import sys

# The directory the viewer is served from.  The platform serves it straight
# from the image, so this is where the Debian package puts it.
NOVNC_DIR = os.environ.get("VNC_WEB_DIR", "/usr/share/novnc")
RFB_PATH = os.path.join(NOVNC_DIR, "core", "rfb.js")

# Every edit names the place it changes and the text it expects to find.  The
# text is matched exactly, so a viewer that has been changed by somebody else
# is reported rather than half patched.
EDITS: list[tuple[str, bytes, bytes]] = [
    (
        "the context menu handler is bound",
        b"            handleMouse: this._handleMouse.bind(this),\n",
        b"            handleMouse: this._handleMouse.bind(this),\n"
        b"            handleContextMenu: this._handleContextMenu.bind(this),\n",
    ),
    (
        "the document blocks the browser's menu",
        b"        // preventDefault() on mousedown doesn't stop this event for some\n"
        b"        // reason so we have to explicitly block it\n"
        b"        this._canvas.addEventListener('contextmenu', this._eventHandlers.handleMouse);\n",
        b"        // preventDefault() on mousedown doesn't stop this event for some\n"
        b"        // reason so we have to explicitly block it\n"
        b"        this._canvas.addEventListener('contextmenu', this._eventHandlers.handleMouse);\n"
        b"        // The browser's own menu is opened for the element under the\n"
        b"        // pointer, which is not always the picture, so it is blocked on\n"
        b"        // the document as well.  The operator works inside the machine\n"
        b"        // and not inside the page, and a menu over the screen hides what\n"
        b"        // they are working on.\n"
        b"        document.addEventListener('contextmenu',\n"
        b"                                  this._eventHandlers.handleContextMenu, true);\n",
    ),
    (
        "the document handler is unbound",
        b"        this._canvas.removeEventListener('contextmenu', this._eventHandlers.handleMouse);\n",
        b"        this._canvas.removeEventListener('contextmenu', this._eventHandlers.handleMouse);\n"
        b"        document.removeEventListener('contextmenu',\n"
        b"                                     this._eventHandlers.handleContextMenu, true);\n",
    ),
    (
        "a right click on its own reaches the machine",
        b"        if ((ev.type === 'click') || (ev.type === 'contextmenu')) {\n"
        b"            return;\n"
        b"        }\n",
        b"        if (ev.type === 'click') {\n"
        b"            return;\n"
        b"        }\n"
        b"\n"
        b"        if (ev.type === 'contextmenu') {\n"
        b"            // A right click normally arrives as a mousedown and a\n"
        b"            // mouseup, and the machine has already been told about it.\n"
        b"            // Some browsers and trackpads report only the context\n"
        b"            // menu event, and the right click would then never reach\n"
        b"            // the machine, so it is sent here when the right button is\n"
        b"            // not already down.\n"
        b"            if ((this._mouseButtonMask & 0x4) === 0) {\n"
        b"                const cpos = clientToElement(ev.clientX, ev.clientY,\n"
        b"                                             this._canvas);\n"
        b"                this._handleMouseButton(cpos.x, cpos.y,\n"
        b"                                        this._mouseButtonMask | 0x4);\n"
        b"                this._handleMouseButton(cpos.x, cpos.y,\n"
        b"                                        this._mouseButtonMask & ~0x4);\n"
        b"            }\n"
        b"            return;\n"
        b"        }\n",
    ),
    (
        "the context menu handler is defined",
        b"    _handleMouseButton(x, y, bmask) {\n",
        b"    _handleContextMenu(ev) {\n"
        b"        // The browser's own context menu is not wanted over the screen:\n"
        b"        // the operator works inside the machine, not inside the page.\n"
        b"        // The event is caught on the document so that the menu is\n"
        b"        // blocked whatever is under the pointer.\n"
        b"        ev.preventDefault();\n"
        b"    }\n"
        b"\n"
        b"    _handleMouseButton(x, y, bmask) {\n",
    ),
]


def _balanced(text: bytes) -> bool:
    """True when the brackets in the file still pair up."""

    for opener, closer in ((b"{", b"}"), (b"(", b")"), (b"[", b"]")):
        if text.count(opener) != text.count(closer):
            return False
    return True


def repair() -> int:
    """Patch the viewer in place and report what was done."""

    if not os.path.exists(RFB_PATH):
        print(f"novnc: there is no viewer at {RFB_PATH}; nothing to repair")
        return 0

    with open(RFB_PATH, "rb") as handle:
        original = handle.read()

    text = original
    applied: list[str] = []
    already: list[str] = []
    failed: list[str] = []
    for name, old, new in EDITS:
        if new in text:
            already.append(name)
            continue
        if text.count(old) != 1:
            failed.append(name)
            continue
        text = text.replace(old, new, 1)
        applied.append(name)

    for name in applied:
        print(f"novnc: repaired {name}")
    for name in already:
        print(f"novnc: already repaired {name}")
    for name in failed:
        print(f"novnc: the viewer does not have the place to repair: {name}")

    if not applied:
        print("novnc: the viewer was left alone")
        return 0

    if not _balanced(text):
        # A viewer that does not parse is worse than one that is only partly
        # repaired, so the file is put back the way it was.
        with open(RFB_PATH, "wb") as handle:
            handle.write(original)
        print("novnc: the repaired viewer does not parse; it was put back")
        return 1

    with open(RFB_PATH, "wb") as handle:
        handle.write(text)
    print(f"novnc: {len(applied)} repair(s) applied, {len(already)} already there")
    return 0


if __name__ == "__main__":
    sys.exit(repair())
