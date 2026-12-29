"""agent-tool-base: what every agent service on the machine needs to offer tools to a chat agent.

    mcp      the MCP protocol (JSON-RPC): initialize, ping, tools/list, tools/call
    server   the HTTP endpoint on loopback with one bearer token per chat client
    tokens   the token files of the chat clients
    access   the access report: which client may use which tool, which credentials stand behind them
    testing  for tests: a request through the handler without a socket, a mailbox without a server

For a service that holds a mailbox (since 1.1.0):

    mailfilter  the fixed filter between a mail and a chat agent: plain text, no hidden text, links replaced
    imap        the mailbox: list, fetch, move, append a draft; no delete, no send
    mailtools   the four tools (list, read, move, draft) with their checks, ready to add to a service
    mailcheck   the check a mail's text has to pass, asked of another service on loopback

A service keeps its tools, its credentials and its rules. See README.md."""
from .version import __version__

__all__ = ["__version__"]
