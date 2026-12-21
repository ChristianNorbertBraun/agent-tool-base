# agent-tool-base

The part that every agent service on one machine needs in order to offer tools to a chat agent, once instead of
once per service: the MCP protocol, the HTTP endpoint with one bearer token per chat client, the token files, and
the access report. Python 3.11+, standard library only.

A service keeps what is its own: its tools, its credentials, its rules and its config. This package holds no
credential and makes no request to anything.

## What is in it

| Module | What it does |
|---|---|
| `mcp` | JSON-RPC 2.0 with `initialize`, `ping`, `tools/list`, `tools/call`. Checks every message before the service sees it. |
| `server` | `POST /mcp` on 127.0.0.1. Refuses a foreign Host, any Origin, an unknown token, other paths and methods, large or broken bodies, long batches. Logs nothing of a request. |
| `tokens` | The files `token-<client>` in a service's config directory: who the chat clients are. |
| `testing` | For tests only: one HTTP request through a handler without a socket. |
| `access` | The access report: per client its tools with an access class, per credential its name, kind and age. Never a secret. |

## How a service uses it

```python
from agent_tool_base import mcp, server, tokens

def tools(client):                    # what this client may see
    return TOOLS

def call(name, args, client):         # one tool call; the client is the holder of the token
    if name not in HANDLERS:
        raise mcp.unknown_tool()      # also for a tool the client may not use
    try:
        return mcp.text(HANDLERS[name](args, client))
    except Refused as e:
        return mcp.text(f"rejected: {e}", error=True)
    except Exception as e:            # never leak internals to the chat agent
        return mcp.text(f"failed: {type(e).__name__}", error=True)

endpoint = mcp.Endpoint("my-service", __version__, tools, call)
server.serve(endpoint.handle, tokens.load_all(config_dir), port, log=print)
```

The access report, at service start:

```python
from agent_tool_base import access

data = access.report("my-service", __version__, bridge, tokens.files(config_dir),
                     [access.Credential("paperless", "api-token", (token_file,))], now)
access.write(data, Path("/srv/agent-access"), "my-service")
```

`bridge.access(client)` returns the client's tools as `{"name", "group", "class"}`; the classes are
`own-read`, `foreign-read`, `internal-write`, `outward-write` (see `access.py`).

## How it reaches a service

It is not in the service's repository and not on PyPI. The service names it in its `selfupdate.toml`, and
[agent-tool-selfupdate](https://github.com/ChristianNorbertBraun/agent-tool-selfupdate) (1.1.0 or newer) installs
exactly that release next to the service's package, after running these tests in its sandbox:

```toml
[[packages]]
repo = "ChristianNorbertBraun/agent-tool-base"
name = "agent_tool_base"
version = "==1.0.0"
```

For development and CI, `python3 -m agent_tool_selfupdate fetch --publisher <login> --into .` puts it into the
service's checkout (where it is in `.gitignore`).

## Versions

A release is a tag `vX.Y.Z` that equals `agent_tool_base/version.py`. Patch: fixes. Minor: additions. Major:
anything a service must change for, and any change to the format of the access report.

## Tests

```sh
python3 -m unittest discover -s tests
```

`agent_tool_base.testing` has a fake connection and `request(...)`, so a service tests its handler without a socket.

MIT license.
