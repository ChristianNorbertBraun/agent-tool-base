"""The bearer tokens of the chat clients: one file `token-<client>` per client in the service's config
directory (mode 600). The file name is the client's name; whoever holds the token is that client.

Errors are `TokenError` with a text that names the file but never its content or its directory.
"""
from __future__ import annotations

import re
from pathlib import Path

PREFIX = "token-"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")
MIN_LENGTH = 32


class TokenError(ValueError):
    """A token file is missing, unreadable or not a token."""


def load(path: Path) -> str:
    """The token in one file."""
    try:
        token = path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        raise TokenError(f"cannot read {path.name}") from None
    if len(token) < MIN_LENGTH or not TOKEN_RE.fullmatch(token):
        raise TokenError(f"{path.name} is not a token (too short or odd characters)")
    return token


def files(conf: Path) -> dict[str, Path]:
    """{client name: its token file} for every `token-<client>` in `conf`. Reads no token."""
    found = {p.name[len(PREFIX):]: p for p in sorted(conf.glob(f"{PREFIX}*")) if p.is_file()}
    for name in found:
        if not NAME_RE.fullmatch(name):
            raise TokenError(f"{PREFIX}{name}: a client name is lowercase letters, digits and dashes")
    return found


def load_all(conf: Path) -> dict[str, str]:
    """{client name: token} for every chat client; at least one must exist, and no two may share a token (the holder of a token is exactly one client)."""
    found = {name: load(path) for name, path in files(conf).items()}
    if not found:
        raise TokenError(f"no token file ({PREFIX}<client>) in {conf.name}")
    if len(set(found.values())) != len(found):
        raise TokenError("two clients have the same token: every client needs its own")
    return found
