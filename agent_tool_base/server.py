"""The HTTP endpoint a chat agent talks to: POST /mcp on 127.0.0.1 with a bearer token, JSON in, JSON out.

What it refuses before a service sees anything: a Host that is not loopback or any Origin header (DNS
rebinding, browser pages), an unknown token, another path or method, a body that is too large, a broken
length, a batch that is empty or too long. A client that sends nothing is dropped after `TIMEOUT` seconds.
Nothing of a request is ever logged: not the request line, not a header, not the body.
"""
from __future__ import annotations

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

PATH = "/mcp"
MAX_BODY = 100_000
MAX_BATCH = 10   # MCP 2025-06-18 has no batches; older clients send a few at most
TIMEOUT = 30     # seconds a client may take to send its request

Handle = Callable[[Any, str], "dict | None"]


class BadJson(ValueError):
    pass


def _no_constant(name: str):
    raise BadJson(name)  # NaN and Infinity are not JSON: an answer that echoes them would not be either


def _rpc_error(code: int, message: str) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}).encode()


def make_handler(handle: Handle, tokens: dict[str, str], log: Callable[[str], None] | None = None, *,
                 max_body: int = MAX_BODY, max_batch: int = MAX_BATCH, timeout: float = TIMEOUT):
    """`handle(message, client)` answers one JSON-RPC message (mcp.Endpoint.handle). `tokens` is
    {client name: bearer token}. `log` gets one line when `handle` raises: the kind of error, nothing else."""
    if not tokens:
        raise ValueError("no client token")
    if any(not isinstance(token, str) or not token.strip() for token in tokens.values()):
        raise ValueError("a client has an empty token")
    if len(set(tokens.values())) != len(tokens):  # the holder of a token is exactly one client
        raise ValueError("two clients have the same token")
    expected = {name: f"Bearer {token}".encode() for name, token in tokens.items()}
    wait = timeout

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "agent-tool"
        sys_version = ""
        timeout = wait

        def version_string(self) -> str:  # the default adds " <sys_version>": a trailing space that strict
            return self.server_version   # HTTP clients (h11) refuse as an illegal header value

        def log_message(self, *args):  # request lines are noise and must never include headers
            pass

        def send_error(self, code, message=None, explain=None):
            """What the base class answers to a broken request line or an unknown method: the default is a page
            that quotes the request. Here it is a fixed text, and the connection ends."""
            try:
                self._reply(code if isinstance(code, int) and 400 <= code < 600 else 400, b'{"error":"bad request"}',
                            close=True)
            except OSError:
                pass

        def _reply(self, code: int, body: bytes = b"", close: bool = False) -> None:
            if close:  # the body was not read: the connection must not be used for another request
                self.close_connection = True
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if code == 405:
                self.send_header("Allow", "POST")
            if close:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _client(self) -> str | None:
            """The client name for a valid token, or None after the error was sent."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if host not in ("127.0.0.1", "localhost") or self.headers.get("Origin") is not None:
                self._reply(403, b'{"error":"forbidden"}', close=True)
                return None
            auth = (self.headers.get("Authorization") or "").encode("utf-8", "replace")
            who = None
            for name, value in expected.items():  # no early exit: constant work per request
                if hmac.compare_digest(auth, value):
                    who = name
            if who is None:
                self._reply(401, b'{"error":"unauthorized"}', close=True)
            return who

        def do_POST(self):
            if self.path.split("?", 1)[0] != PATH:
                return self._reply(404, b'{"error":"not found"}', close=True)
            who = self._client()
            if who is None:
                return
            lengths = self.headers.get_all("Content-Length") or []
            length = lengths[0].strip() if len(lengths) == 1 else ""
            if self.headers.get("Transfer-Encoding") is not None or len(self.headers.get_all("Host") or []) != 1:
                return self._reply(400, b'{"error":"bad request"}', close=True)  # ambiguous: where does the body end?
            if not (length.isascii() and length.isdigit()) or len(length) > 9:
                return self._reply(400, b'{"error":"bad length"}', close=True)
            if int(length) > max_body:
                return self._reply(413, b'{"error":"too large"}', close=True)
            raw = self.rfile.read(int(length))
            if len(raw) < int(length):
                return self._reply(400, b'{"error":"incomplete"}', close=True)
            try:
                msg = json.loads(raw or b"null", parse_constant=_no_constant)
            except (ValueError, RecursionError):
                return self._reply(400, _rpc_error(-32700, "parse error"))
            if isinstance(msg, list) and not 0 < len(msg) <= max_batch:
                return self._reply(400, _rpc_error(-32600, "invalid batch"))
            try:
                out = ([r for r in (handle(m, who) for m in msg) if r] if isinstance(msg, list)
                       else handle(msg, who))
                # a lone surrogate (text recognition, a pasted post) cannot be UTF-8: it becomes "?"
                body = json.dumps(out, ensure_ascii=False, allow_nan=False).encode("utf-8", "replace") if out else b""
            except Exception as e:  # never a traceback with request data on stderr, never a hanging client
                if log is not None:
                    log(f"request failed: {type(e).__name__}")
                return self._reply(500, b'{"error":"internal error"}')
            if not out:
                return self._reply(202)  # only notifications
            self._reply(200, body)

        def _not_allowed(self):  # no server-initiated stream, nothing to delete
            self._reply(405, b'{"error":"method not allowed"}', close=True)

        do_GET = do_DELETE = do_PUT = do_PATCH = do_HEAD = do_OPTIONS = _not_allowed

    return Handler


class Server(ThreadingHTTPServer):
    """A client that hangs up, or anything else that escapes a request: one line with the kind of error. The
    default prints a traceback."""
    log: Callable[[str], None] | None = None

    def handle_error(self, request, client_address) -> None:
        import sys

        kind = sys.exc_info()[0]
        if self.log is not None and kind is not None and not issubclass(kind, OSError):
            self.log(f"connection failed: {kind.__name__}")


def serve(handle: Handle, tokens: dict[str, str], port: int, log: Callable[[str], None] | None = None,
          **limits) -> ThreadingHTTPServer:
    """Start the endpoint on 127.0.0.1 in a daemon thread. Call .shutdown() to stop it."""
    server = Server(("127.0.0.1", port), make_handler(handle, tokens, log, **limits))
    server.log = log
    threading.Thread(target=server.serve_forever, name="bridge", daemon=True).start()
    return server
