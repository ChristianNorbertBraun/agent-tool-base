"""agent-tool-base: what every agent service on the machine needs to offer tools to a chat agent.

    mcp      the MCP protocol (JSON-RPC): initialize, ping, tools/list, tools/call
    server   the HTTP endpoint on loopback with one bearer token per chat client
    tokens   the token files of the chat clients
    access   the access report: which client may use which tool, which credentials stand behind them
    testing  for tests: a request through the handler without a socket

A service keeps its tools, its credentials and its rules. See README.md."""
from .version import __version__

__all__ = ["__version__"]
