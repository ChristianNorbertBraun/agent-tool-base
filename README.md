# agent-tool-base

The part that every agent service on one machine needs in order to offer tools to a chat agent, once instead of
once per service: the MCP protocol, the HTTP endpoint with one bearer token per chat client, the token files, and
the access report. Python 3.11+, standard library only.

A service keeps what is its own: its tools, its credentials, its rules and its config. This package holds no
credential. It talks only to what the service's config names: a mailbox (`imap`) and the checking service on
loopback (`mailcheck`).

## What is in it

| Module | What it does |
|---|---|
| `mcp` | JSON-RPC 2.0 with `initialize`, `ping`, `tools/list`, `tools/call`. Checks every message before the service sees it. |
| `server` | `POST /mcp` on 127.0.0.1. Refuses a foreign Host, any Origin, an unknown token, other paths and methods, large or broken bodies, long batches. Logs nothing of a request. |
| `tokens` | The files `token-<client>` in a service's config directory: who the chat clients are. |
| `testing` | For tests only: one HTTP request through a handler without a socket. |
| `access` | The access report: per client its tools with an access class, per credential its name, kind and age. Never a secret. |
| `mailfilter` | A mail as the least a reader needs: plain text without HTML, hidden text or invisible characters, links as `[Link 1: example.org]`. Decides without a model which mail is never handed out (password reset, sign-in code, confirmation). |
| `imap` | A mailbox over IMAP with TLS: list, fetch, move, append a draft. It cannot delete or send, never moves into a trash folder and never marks a mail as read. |
| `mailtools` | The tools `mail_liste`, `mail_lesen`, `mail_verschieben`, `mail_entwurf` with their checks, the `[mail.<name>]` config tables and the entries for the access report. German texts. |
| `mailcheck` | The check a mail's text has to pass, asked of another service on loopback (`gregory_check`): `ok` or `suspicious`, anything else is no verdict. |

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

## Mail (since 1.1.0)

A service that holds a mailbox offers four tools: list, read, move, draft. There is no tool that sends or
deletes; a draft waits in the drafts folder until the owner sends it from his own mail program.

```python
from agent_tool_base import mailcheck, mailtools

found = mailtools.accounts(config.get("mail"), config_dir)      # the [mail.<name>] tables, see accounts()
check = mailcheck.load(config.get("mailcheck"), config_dir)     # the [mailcheck] table: who checks a mail's text
mail = mailtools.MailTools(found, check, state_dir, log=print)  # check(text) -> "ok" or "suspicious"

tools = TOOLS + mail.definitions(client)    # tools/list: only for a client that a mailbox names, with its mailboxes
if name in mail.names():                    # tools/call: for any other client the tools do not exist (unknown tool)
    return mail.call(name, args, client)
report_tools += mail.access(client)         # the access report: group "mail", two foreign-read, two internal-write
report_credentials += mail.credentials()    # one password per mailbox, kind "password"
report_credentials += [mailcheck.credential(config_dir)]   # the token for the checking service
```

The password of a mailbox is the content of `mail-<name>.password` in the config directory (600), never
part of the config file.

Each mailbox names the chat clients that may use it: `clients = ["merlin"]` in its `[mail.<name>]` table, which
is required. A client that no mailbox names has no mail tools, and a client never sees another client's mailbox.

What stands between a mail and the chat agent:

1. `mailfilter`, plain code. The text comes without HTML and without anything hidden from a human reader, and
   links are replaced by their host. A mail about a password, a sign-in code or a confirmation is not handed
   out at all: only sender, subject and date.
2. `check(text)`: a model without tools, run where the owner allows his mail to be read. `mailcheck.Check` asks
   the tool `gregory_check` of a service on loopback (its token: `mailcheck.token` in the config directory). It answers `"ok"` or `"suspicious"`. Any other answer and any failure hold the text back. A verdict is
   kept per text as a hash in `mail-check.json` in the state directory, so a mail is checked once.

`mail_liste` shows sender, subject and date without the model; a subject that reads like an instruction, carries
a link or an address, or belongs to a kind of mail that is never handed out (a code can stand in the subject) is
hidden. The same goes for names of attachments and for addresses whose first part reads like a sentence.
Recipients and attachment names go through the check together with the text. The text stands between two lines
that carry a number made for that one answer, so a mail cannot end its own block.

A mail is never moved into a trash or junk folder (by name, or marked so by the server), and such a folder
cannot be one of a mailbox's folders.

What this does not do: it lowers the chance that a mail talks the chat agent into something, it does not
remove it. A chat agent that can read mail and reach the internet can carry what it read to the outside.
The filter drops what it takes for hidden text, so it can also drop text a reader would see (white text on a
coloured button, parts of a mail whose stylesheet hides something); the mail then says so in a note.
And loopback is shared by all unix users of the machine: while the checking service is down, another user
could listen on its port (see `mailcheck.py`).

## How it reaches a service

It is not in the service's repository and not on PyPI. The service names it in its `selfupdate.toml`, and
[agent-tool-selfupdate](https://github.com/ChristianNorbertBraun/agent-tool-selfupdate) (1.1.0 or newer) installs
exactly that release next to the service's package, after running these tests in its sandbox:

```toml
[[packages]]
repo = "ChristianNorbertBraun/agent-tool-base"
name = "agent_tool_base"
version = "==1.1.0"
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

`agent_tool_base.testing` has a fake connection and `request(...)`, so a service tests its handler without a socket,
and `FakeImap`, a mailbox without a server (`MailTools(..., connect=fake.connect)`).

MIT license.
