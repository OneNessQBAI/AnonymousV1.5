"""The VM screen's window management.

The container runs an X server with a window manager on it.  When the window
manager starts up in the same moment as the applications, it can end up
holding every window in the iconic state: the framebuffer is then black even
though the display itself is alive.  This package speaks the X11 protocol
directly - the image carries no xdotool and no python-xlib - so the platform
can look at the windows and ask the window manager to bring them back.
"""

from . import screen

__all__ = ["screen"]
