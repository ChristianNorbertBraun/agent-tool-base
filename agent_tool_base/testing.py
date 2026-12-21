"""For the tests of this library and of the services that use it: a request through a handler without a socket."""
from __future__ import annotations

import io
import json

TOKEN = "T" * 40


class FakeConnection:
    """Stands in for the client socket, so the request handler runs without any network."""

    def __init__(self, raw: bytes):
        self._in, self.sent = io.BytesIO(raw), io.BytesIO()
        self.timeout = None

    def makefile(self, mode, *args, **kwargs):
        return self._in if "r" in mode else self.sent

    def sendall(self, data):
        self.sent.write(data)

    def settimeout(self, seconds):
        self.timeout = seconds


def request(handler, method="POST", path="/mcp", token=TOKEN, body=None, headers=None, raw_body=None):
    """One HTTP/1.1 request through `handler` (from server.make_handler): (status, headers, body, connection)."""
    payload = raw_body if raw_body is not None else json.dumps(
        body if body is not None else {"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
    hdrs = {"Host": "127.0.0.1:8769", "Content-Type": "application/json", "Content-Length": str(len(payload))}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    hdrs.update(headers or {})
    head = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items() if v is not None)
    conn = FakeConnection(f"{method} {path} HTTP/1.1\r\n{head}\r\n".encode() + payload)
    handler(conn, ("127.0.0.1", 50000), None)
    top, _, rest = conn.sent.getvalue().partition(b"\r\n\r\n")
    lines = top.decode("latin-1").split("\r\n")
    found = {k.strip().lower(): v.strip() for k, v in (line.split(":", 1) for line in lines[1:] if ":" in line)}
    return int(lines[0].split()[1]), found, rest, conn
