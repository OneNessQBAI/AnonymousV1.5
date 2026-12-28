"""A small X11 client.

The container runs an X server with a window manager on it, but it carries
neither xdotool nor python-xlib, so the VM screen's windows are inspected
and repaired by speaking the X11 protocol directly over the display's unix
socket.  Only the requests the platform needs are implemented: read the
window list and a window's state, then ask the window manager to map and
raise a window again.
"""

from __future__ import annotations

import os
import socket
import struct
from typing import Iterable

# Request opcodes used here.
_GET_WINDOW_ATTRIBUTES = 3
_MAP_WINDOW = 8
_CONFIGURE_WINDOW = 12
_QUERY_TREE = 15
_INTERN_ATOM = 16
_GET_PROPERTY = 20
_SEND_EVENT = 25

# Event masks.
_STRUCTURE_NOTIFY = 1 << 17
_SUBSTRUCTURE_NOTIFY = 1 << 19
_SUBSTRUCTURE_REDIRECT = 1 << 20

# The WM_STATE values a window manager uses.
WITHDRAWN = 0
NORMAL = 1
ICONIC = 3

# The map states the X server reports for a window.
UNMAPPED = 0
UNVIEWABLE = 1
VIEWABLE = 2

# The atoms the platform needs, interned once and cached.
_ATOMS = (
    "_NET_ACTIVE_WINDOW",
    "_NET_CLIENT_LIST",
    "_NET_SUPPORTING_WM_CHECK",
    "_NET_WM_NAME",
    "WM_CLASS",
    "WM_NAME",
    "WM_STATE",
)


class X11Error(RuntimeError):
    """The X server refused a request."""


def _pad(length: int) -> int:
    """The padding a request field needs to reach a four byte boundary."""

    return (4 - (length % 4)) % 4


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    """Read exactly ``count`` bytes or raise."""

    chunks: list[bytes] = []
    remaining = count
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise X11Error("the X server closed the connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _setup_request(name: bytes, data: bytes) -> bytes:
    """The connection setup request that opens an X session."""

    return (
        struct.pack(
            "<BBHHHHH",
            0x6C,  # little endian
            0,
            11,  # protocol major
            0,  # protocol minor
            len(name),
            len(data),
            0,
        )
        + name
        + b"\0" * _pad(len(name))
        + data
        + b"\0" * _pad(len(data))
    )


def _auth_candidates() -> list[tuple[bytes, bytes]]:
    """The authorisation pairs to try, in order.

    The display in the container runs with access control disabled, so an
    empty authorisation is normally accepted.  The cookie from the
    authority file is kept as a fallback for a display that does want one.
    """

    pairs: list[tuple[bytes, bytes]] = [(b"", b"")]
    path = os.environ.get("XAUTHORITY") or os.path.expanduser("~/.Xauthority")
    try:
        with open(path, "rb") as handle:
            blob = handle.read()
    except OSError:
        return pairs
    offset = 0
    while offset + 2 <= len(blob):
        try:
            offset += 2  # family
            fields = []
            for _ in range(3):
                length = struct.unpack_from(">H", blob, offset)[0]
                offset += 2
                fields.append(blob[offset : offset + length])
                offset += length
            length = struct.unpack_from(">H", blob, offset)[0]
            offset += 2
            secret = blob[offset : offset + length]
            offset += length
        except (struct.error, IndexError):
            break
        if fields[1] == b"MIT-MAGIC-COOKIE-1":
            pairs.append((b"MIT-MAGIC-COOKIE-1", secret))
    return pairs


class Display:
    """A connection to an X server, spoken over its unix socket."""

    def __init__(self, display: str | None = None) -> None:
        self.display = display or os.environ.get("DISPLAY", ":1")
        self._sock: socket.socket | None = None
        self._sequence = 0
        self._atoms: dict[str, int] = {}
        self.root = 0
        self._connect()

    # -- connection ----------------------------------------------------

    def _connect(self) -> None:
        number = self.display.split(":")[-1].split(".")[0]
        path = f"/tmp/.X11-unix/X{number}"
        last: Exception | None = None
        if not hasattr(socket, "AF_UNIX"):
            # The X server is reached over a unix socket, so a platform
            # without them cannot show the screen at all.  This is reported
            # the same way as a display that does not answer.
            raise X11Error(
                f"the X display {self.display} did not answer: "
                "this platform has no unix domain sockets"
            )
        for name, data in _auth_candidates():
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                sock.connect(path)
                sock.sendall(_setup_request(name, data))
                head = _recv_exact(sock, 8)
                if head[0] != 1:
                    raise X11Error(
                        "the X server refused the connection "
                        f"(status {head[0]})"
                    )
                body = _recv_exact(sock, struct.unpack_from("<H", head, 6)[0] * 4)
                self._sock = sock
                self._read_setup(body)
                return
            except (OSError, X11Error) as exc:
                last = exc
        raise X11Error(f"the X display {self.display} did not answer: {last}")

    def _read_setup(self, body: bytes) -> None:
        """Pull the root window out of the connection setup reply."""

        vendor = struct.unpack_from("<H", body, 16)[0]
        formats = body[21]
        offset = 32 + vendor + _pad(vendor) + formats * 8
        self.root = struct.unpack_from("<I", body, offset)[0]

    def close(self) -> None:
        """Close the connection."""

        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self) -> "Display":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- requests ------------------------------------------------------

    def _request(self, opcode: int, data: bytes = b"", flag: int = 0) -> bytes:
        """Send a request and return the reply body."""

        if self._sock is None:
            raise X11Error("the X connection is closed")
        self._sequence = (self._sequence + 1) & 0xFFFF
        # The length field counts the whole request in four byte units,
        # the four byte header included.
        packet = struct.pack("<BBH", opcode, flag, 1 + len(data) // 4) + data
        self._sock.sendall(packet)
        while True:
            head = _recv_exact(self._sock, 32)
            kind = head[0]
            if kind == 0:
                raise X11Error(
                    f"the X server refused the request (code {head[1]}, "
                    f"major opcode {head[10]})"
                )
            if kind == 1:
                extra = struct.unpack_from("<I", head, 4)[0] * 4
                return head + (_recv_exact(self._sock, extra) if extra else b"")
            # An event arrived while the reply was pending.  Only a generic
            # event carries extra data; every other event is 32 bytes long.
            if kind == 35:
                extra = struct.unpack_from("<I", head, 4)[0] * 4
                if extra:
                    _recv_exact(self._sock, extra)

    def _notify(self, opcode: int, data: bytes = b"") -> None:
        """Send a request that carries no reply."""

        if self._sock is None:
            raise X11Error("the X connection is closed")
        self._sequence = (self._sequence + 1) & 0xFFFF
        packet = struct.pack("<BBH", opcode, 0, 1 + len(data) // 4) + data
        self._sock.sendall(packet)

    # -- atoms and properties -------------------------------------------

    def intern_atom(self, name: str, only_if_exists: bool = False) -> int:
        """The atom id of a name, interned once and cached."""

        if name in self._atoms:
            return self._atoms[name]
        raw = name.encode("latin-1")
        data = struct.pack("<HH", len(raw), 0) + raw + b"\0" * _pad(len(raw))
        reply = self._request(_INTERN_ATOM, data)
        atom = struct.unpack_from("<I", reply, 8)[0]
        if only_if_exists and atom == 0:
            raise X11Error(f"the atom {name} does not exist")
        self._atoms[name] = atom
        return atom

    def get_property(
        self, window: int, property: str, maximum: int = 4096
    ) -> tuple[int, bytes]:
        """Read a property: its format and its bytes."""

        atom = self.intern_atom(property)
        data = struct.pack("<IIIII", window, atom, 0, 0, maximum)
        reply = self._request(_GET_PROPERTY, data)
        fmt = reply[1]
        length = struct.unpack_from("<I", reply, 16)[0]
        value = reply[32 : 32 + length * (fmt // 8 if fmt else 1)]
        return fmt, value

    def get_cardinal_property(self, window: int, property: str) -> list[int]:
        """Read a property that holds a list of 32 bit values."""

        fmt, value = self.get_property(window, property)
        if fmt != 32:
            return []
        return list(struct.unpack(f"<{len(value) // 4}I", value))

    def get_text_property(self, window: int, property: str) -> str:
        """Read a property that holds text."""

        _fmt, value = self.get_property(window, property)
        return value.split(b"\0", 1)[0].decode("latin-1", "replace")

    # -- window state ---------------------------------------------------

    def client_list(self) -> list[int]:
        """The windows the window manager is looking after."""

        return self.get_cardinal_property(self.root, "_NET_CLIENT_LIST")

    def has_window_manager(self) -> bool:
        """True when a window manager is managing the display.

        A window manager announces itself with a check window on the root.
        The announcement outlives the manager: the property stays on the
        root after the manager has died, so the check window itself is
        asked for.  A manager that is gone took its windows with it.
        """

        try:
            checks = self.get_cardinal_property(self.root, "_NET_SUPPORTING_WM_CHECK")
        except X11Error:
            return False
        if not checks:
            return False
        try:
            self.window_attributes(checks[0])
        except X11Error:
            # The check window is gone, so the manager that owned it is too.
            return False
        return True

    def children(self, window: int) -> list[int]:
        """The windows the server has parented to a window."""

        reply = self._request(_QUERY_TREE, struct.pack("<I", window))
        count = struct.unpack_from("<H", reply, 16)[0]
        if not count:
            return []
        return list(struct.unpack_from(f"<{count}I", reply, 32))

    def window_attributes(self, window: int) -> tuple[int, bool]:
        """A window's map state and whether it ignores the window manager.

        The map state says whether the window is on the screen: an unmapped
        window is not drawn at all, an unviewable one is hidden behind its
        parent, and a viewable one is painted.
        """

        reply = self._request(
            _GET_WINDOW_ATTRIBUTES, struct.pack("<I", window)
        )
        # The reply carries the map state and the override-redirect flag in
        # its last two bytes.
        return reply[26], bool(reply[27])

    def map_state(self, window: int) -> int:
        """A window's map state."""

        return self.window_attributes(window)[0]

    def window_state(self, window: int) -> int:
        """The WM_STATE of a window: withdrawn, normal or iconic."""

        try:
            fmt, value = self.get_property(window, "WM_STATE")
        except X11Error:
            return WITHDRAWN
        if fmt != 32 or len(value) < 4:
            return WITHDRAWN
        return struct.unpack_from("<I", value, 0)[0]

    def window_name(self, window: int) -> str:
        """The title of a window, preferring the unicode name."""

        for prop in ("_NET_WM_NAME", "WM_NAME"):
            try:
                name = self.get_text_property(window, prop)
            except X11Error:
                continue
            if name:
                return name
        return ""

    def window_class(self, window: int) -> str:
        """The class of a window, as the window manager sees it."""

        try:
            return self.get_text_property(window, "WM_CLASS")
        except X11Error:
            return ""

    # -- actions ---------------------------------------------------------

    def map_window(self, window: int) -> None:
        """Ask the server to map a window."""

        self._notify(_MAP_WINDOW, struct.pack("<I", window))

    def send_client_message(
        self,
        destination: int,
        message_type: str,
        values: Iterable[int] = (),
        mask: int | None = None,
    ) -> None:
        """Send a client message to a window.

        A client message is only delivered when the receiver has one of the
        mask's bits selected on the destination window, so the mask decides
        who hears it.  The window manager listens on the root for some
        messages and on the client window itself for others.
        """

        atom = self.intern_atom(message_type)
        data = b"".join(struct.pack("<i", int(v)) for v in values)
        data += b"\0" * (20 - len(data))
        event = struct.pack("<BBHII", 33, 32, 0, destination, atom) + data
        if mask is None:
            mask = _SUBSTRUCTURE_REDIRECT | _SUBSTRUCTURE_NOTIFY
        payload = struct.pack("<II", destination, mask) + event
        # A client message carries no reply of its own.
        self._notify(_SEND_EVENT, payload)

    def activate(self, window: int) -> None:
        """Ask the window manager to activate and de-iconify a window.

        The message goes to the window itself, because that is where the
        window manager listens for it, and the source indication of two
        says the request comes from a pager: that is what tells the window
        manager that an iconic window is meant to be shown again rather
        than merely focused.
        """

        self.send_client_message(
            window, "_NET_ACTIVE_WINDOW", (window, 2, 0, 0, 0), mask=_STRUCTURE_NOTIFY
        )
