"""The MCP protocol as far as a tool server needs it: JSON-RPC 2.0 with initialize, ping, tools/list and
tools/call. No sessions, no resources, no prompts, no server-initiated messages.

A service builds one `Endpoint` with two functions of its own: `tools(client)` lists what that client may
see, `call(name, arguments, client)` runs one tool and returns `text(...)`. Everything a client sends is
checked here before the service sees it; the client is always the holder of the bearer token (the HTTP
layer says who), never something a request claims.
"""
from __future__ import annotations

from typing import Any, Callable

PROTOCOL = "2025-03-26"
SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")


class RpcError(Exception):
    """A protocol error (not a tool that failed): -32602 for an unknown tool, -32601 for an unknown method."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def text(value: str, error: bool = False) -> dict:
    """The result of a tool call. A tool that refused or failed is a result with `error`, not an RpcError."""
    return {"content": [{"type": "text", "text": value}], "isError": error}


def unknown_tool() -> RpcError:
    """Also for a tool the client may not use: it must look exactly like one that does not exist."""
    return RpcError(-32602, "unknown tool")


def _error(msg_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


class Endpoint:
    def __init__(self, name: str, version: str, tools: Callable[[str], list[dict]],
                 call: Callable[[str, dict, str], dict]):
        self.name, self.version, self._tools, self._call = name, version, tools, call

    def handle(self, msg: Any, who: str) -> dict | None:
        """One JSON-RPC message from the client `who`: its answer, or None for a notification."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _error(None, -32600, "invalid request")
        if "id" not in msg:  # notification (e.g. notifications/initialized): no response
            return None
        msg_id = msg["id"]
        if isinstance(msg_id, bool) or not isinstance(msg_id, (str, int, float, type(None))):
            return _error(None, -32600, "invalid request")
        try:
            result = self._dispatch(msg.get("method"), msg.get("params"), who)
        except RpcError as e:
            return _error(msg_id, e.code, e.message)
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _dispatch(self, method: Any, params: Any, who: str) -> dict:
        if params is None:
            params = {}
        if method == "initialize":
            wanted = params.get("protocolVersion") if isinstance(params, dict) else None
            return {"protocolVersion": wanted if isinstance(wanted, str) and wanted in SUPPORTED else PROTOCOL,
                    "capabilities": {"tools": {}}, "serverInfo": {"name": self.name, "version": self.version}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self._tools(who)}
        if method == "tools/call":
            if not isinstance(params, dict):
                raise RpcError(-32602, "invalid params")
            name, args = params.get("name"), params.get("arguments")
            if not args and not isinstance(args, dict):
                args = {}  # no arguments: some clients send null, [] or "" for that
            if not isinstance(args, dict):
                raise RpcError(-32602, "invalid params")
            if not isinstance(name, str):
                raise unknown_tool()
            return self._call(name, args, who)
        raise RpcError(-32601, "method not found")
