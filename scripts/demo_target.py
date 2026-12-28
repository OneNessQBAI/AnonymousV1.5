"""A deliberately vulnerable target for exercising the agent loop end to end.

The service listens on 127.0.0.1 only, uses nothing but the standard library,
and exists so a mission can be run against a target whose weaknesses are known
in advance.  It is a test fixture, not a platform component.

    python3 scripts/demo_target.py --port 9000

Deliberate weaknesses:

* ``Server`` header discloses ``DemoBank/0.9`` (outdated version).
* ``/admin`` is served without authentication (broken access control).
* ``/api/user?id=N`` returns any account, including its password hash (IDOR).
* ``/login`` accepts ``admin/admin`` (default credentials).
* ``/files?name=...`` joins the path without normalising it (traversal).
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BANNER = "DemoBank/0.9"

USERS = {
    "1": {
        "user": "admin",
        "role": "administrator",
        "password_hash": "5f4dcc3b5aa765d61d8327deb882cf99",
    },
    "2": {
        "user": "auditor",
        "role": "auditor",
        "password_hash": "e10adc3949ba59abbe56e057f20f883e",
    },
}

INDEX = """<!doctype html><title>DemoBank Online</title>
<h1>DemoBank Online</h1><p>version 0.9</p>
<ul>
  <li><a href="/login">Sign in</a></li>
  <li><a href="/api/user?id=1">Account 1</a></li>
  <li><a href="/admin">Administration</a></li>
</ul>"""


class DemoHandler(BaseHTTPRequestHandler):
    """Serves the fixture and records every request on stdout."""

    server_version = BANNER

    def _reply(self, status: int, body: str, content_type: str = "text/html") -> None:
        payload = body.encode("utf-8", errors="replace")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Server", BANNER)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        if parsed.path == "/":
            return self._reply(200, INDEX)
        if parsed.path == "/admin":
            return self._reply(200, "<h1>Administration</h1><p>Users: 2</p>")
        if parsed.path == "/login":
            return self._reply(
                200,
                "<form method=post action=/login>"
                "user <input name=user> pass <input name=pass></form>",
            )
        if parsed.path == "/api/user":
            user = USERS.get((query.get("id") or [""])[0])
            if user is None:
                return self._reply(
                    404, json.dumps({"error": "no such user"}), "application/json"
                )
            return self._reply(200, json.dumps(user), "application/json")
        if parsed.path == "/files":
            name = (query.get("name") or [""])[0]
            # Deliberate traversal: the path is never normalised.
            try:
                with open(
                    "/" + name.lstrip("/"), "r", encoding="utf-8", errors="replace"
                ) as handle:
                    return self._reply(200, handle.read()[:4000], "text/plain")
            except OSError as exc:
                return self._reply(404, f"cannot read {name}: {exc}", "text/plain")
        return self._reply(404, "<h1>not found</h1>")

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        form = parse_qs(body)
        if urlparse(self.path).path == "/login":
            user = (form.get("user") or [""])[0]
            password = (form.get("pass") or [""])[0]
            if user == "admin" and password == "admin":
                return self._reply(200, "welcome admin; session=admin-token-1")
            return self._reply(401, "invalid credentials")
        return self._reply(404, "not found")

    def log_message(self, fmt: str, *args) -> None:
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="DemoBank fixture")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), DemoHandler)
    print(f"{BANNER} listening on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
