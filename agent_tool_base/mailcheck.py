"""The check a mail's text has to pass, asked of another service on this machine.

`Check` is what `mailtools.MailTools` takes as `check`: it sends the filtered text to the tool `gregory_check`
of an MCP endpoint on loopback and returns `"ok"` or `"suspicious"`. Whatever else happens (no token, the
service is down, it refuses, it answers something else) raises `CheckError`, which the mail tools treat as
"not checked": the text is held back.

    [mailcheck]
    url = "http://127.0.0.1:8768/mcp"   # the endpoint of the service that checks; loopback only
    timeout_seconds = 40                # optional

The bearer token for that service is the content of `mailcheck.token` in the config directory.

What this cannot tell: whether the program that answers on that port is the checking service. While that
service is down, another unix user of the machine could listen there, get the token and the text and answer
`ok`. Loopback is shared by everyone on the machine; keep the checking service running and the machine's
users few.
"""
from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from . import access

TOOL = "gregory_check"
VERDICTS = ("ok", "suspicious")
URL_RE = re.compile(r"http://127\.0\.0\.1:(\d{4,5})/mcp")
TOKEN_FILE = "mailcheck.token"
MAX_ANSWER = 100_000


class CheckError(Exception):
    """No verdict. The text is fixed and holds nothing of the request or the answer."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the token and the text must never follow a redirect to another place


def _post(url: str, headers: dict, body: bytes, timeout: int) -> tuple[int, bytes]:
    """One POST to loopback, without proxies and without redirects."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(MAX_ANSWER + 1)
    except urllib.error.HTTPError as e:
        return e.code, b""


class Check:
    def __init__(self, url: str, token_file: Path, timeout: int = 40, post: Callable = _post):
        if not isinstance(url, str) or not URL_RE.fullmatch(url):
            raise ValueError("[mailcheck] url must be an endpoint on this machine, like http://127.0.0.1:8768/mcp")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 5 <= timeout <= 300:
            raise ValueError("[mailcheck] timeout_seconds must be a whole number from 5 to 300")
        self.url, self.token_file, self.timeout, self._post = url, Path(token_file), timeout, post

    def __call__(self, text: str) -> str:
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            raise CheckError("the token for the check is missing") from None
        if not token or any(ch.isspace() or not ch.isprintable() for ch in token):
            raise CheckError("the token for the check is missing")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": TOOL, "arguments": {"text": text}}}).encode()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        try:
            status, raw = self._post(self.url, headers, body, self.timeout)
        except (OSError, http.client.HTTPException):
            raise CheckError("the checking service cannot be reached") from None
        if status != 200 or len(raw) > MAX_ANSWER:
            raise CheckError("the checking service refused the request")
        try:
            result = json.loads(raw)["result"]
            verdict = result["content"][0]["text"]
            failed = result.get("isError", False)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise CheckError("the checking service gave no verdict") from None
        if failed is not False or verdict not in VERDICTS:
            raise CheckError("the checking service gave no verdict")
        return verdict


def load(table: object, config_dir: Path, post: Callable = _post) -> Check | None:
    """The `[mailcheck]` table of a config as a `Check`, or None when it is missing. Raises ValueError."""
    if table is None:
        return None
    if not isinstance(table, dict):
        raise ValueError("[mailcheck] must be a table")
    unknown = set(table) - {"url", "timeout_seconds"}
    if unknown:
        raise ValueError(f"[mailcheck] unknown key {sorted(unknown)[0]}")
    return Check(table.get("url"), Path(config_dir) / TOKEN_FILE, table.get("timeout_seconds", 40), post)


def credential(config_dir: Path) -> access.Credential:
    """For the access report: the token this service holds for the checking service."""
    return access.Credential("mailcheck", "bearer", (Path(config_dir) / TOKEN_FILE,))
