"""Target and scope parsing.

A scope is what the operator typed: ``host``, ``host:port`` or a full URL.
It is parsed in exactly one place, so the console, the salvo and the
authorization record all agree on what is being attacked.

This module exists because of a specific bug.  The target text was split on
the first colon, so ``https://example.com`` became the host ``https`` with no
port, and the sweep then aimed at ``http://https/`` - a name that resolves
nowhere.  Every command in that mission ended in curl's exit code 28
("operation timeout"), which looked like a broken platform rather than a
broken parser.  One parser, with one rule, removes that class of failure.
"""

from __future__ import annotations

from urllib.parse import urlsplit

#: The address the platform sweeps when the operator names no target.  It is
#: the platform's own loopback surface, which is a real HTTP service.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

#: Words that are a scheme rather than a hostname.  ``https`` on its own is
#: not a host: it is the operator telling us the protocol and nothing else.
SCHEME_WORDS: frozenset[str] = frozenset(
    {"http", "https", "ftp", "ftps", "ssh", "sftp", "smb", "rtsp", "ws", "wss"}
)


def split_target(text: str) -> tuple[str, int | None, str]:
    """Split operator text into ``(host, port, scheme)``.

    ``port`` is ``None`` when the text names no port, so the caller can tell
    "no port given" from "port 80 given".  ``scheme`` is empty when the text
    names no scheme.
    """

    value = (text or "").strip()
    if not value:
        return "", None, ""

    scheme = ""
    if "://" in value:
        scheme, _, value = value.partition("://")
        scheme = scheme.strip().lower()
        value = value.split("/", 1)[0]
        if "@" in value:  # strip any userinfo
            value = value.rsplit("@", 1)[1]

    host, _, port_text = value.partition(":")
    host = host.strip()
    port = int(port_text) if port_text.isdigit() else None

    # A bare scheme word is not a hostname.  Treating it as one is what aimed
    # a thousand commands at a host that does not exist.
    if not scheme and host.lower() in SCHEME_WORDS:
        return "", None, ""

    return host, port, scheme


def parse_scope(scope: str) -> tuple[str, int, str, str]:
    """Return ``(host, port, url, scheme)`` for an engagement scope.

    A scope is ``host``, ``host:port`` or a full URL.  When the operator sends
    no target at all the salvo still fires: it sweeps the platform's own
    loopback surface, which is a real HTTP service with real responses.
    """

    host, port, scheme = split_target(scope)
    if not host:
        host, port, scheme = DEFAULT_HOST, DEFAULT_PORT, ""

    if not scheme:
        scheme = "https" if port == 443 else "http"
    if port is None:
        port = 443 if scheme == "https" else 80

    if scheme == "https" and port == 443:
        url = f"https://{host}"
    else:
        url = f"{scheme}://{host}:{port}"

    return host, port, url, scheme


def is_valid_target(text: str) -> bool:
    """True when the text names a host the platform can actually aim at."""

    host, _, _ = split_target(text)
    if not host:
        return False
    return host.lower() == "localhost" or "." in host
