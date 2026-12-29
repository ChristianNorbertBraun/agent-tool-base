"""A mailbox over IMAP, as far as a tool needs it: list, fetch, move, and append a draft.

There is no way here to delete a mail or to send one. A move never goes into a trash folder. Marking a
mail as read does not happen either: everything is fetched with PEEK.

Every call opens its own connection over TLS, logs in with the password from the account's file and closes
it again. A folder name always comes from the service's config (the caller checks that), a message is named
by `<uidvalidity>-<uid>`, digits only: nothing a chat agent sends reaches the server as a command.

Errors are `MailError` with a fixed text. Nothing of the server's answer, the password or the address is in it.
"""
from __future__ import annotations

import base64
import imaplib
import re
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

TIMEOUT = 20                 # seconds for connecting and for each answer
MAX_FETCH = 2_000_000        # bytes of one mail that are fetched; the rest is cut off
MAX_LIST = 30                # mails one list call returns at most
MAX_DRAFT = 200_000          # bytes of a draft

# A part of a folder's path that means trash, lowercase. A server that marks a folder as trash or junk
# (SPECIAL-USE \Trash, \Junk) is believed as well.
TRASH_NAMES = frozenset({
    "trash", "papierkorb", "deleted", "deleted items", "deleted messages", "gelöschte elemente", "gelöschte objekte",
    "gelöscht", "bin", "corbeille", "éléments supprimés", "papelera", "cestino", "prullenbak", "müll",
    # a junk folder is emptied by the server after some days: moving there is deleting later
    "junk", "junk-e-mail", "junk e-mail", "spam", "spamverdacht", "unerwünscht", "bulk mail", "bulk"})
TRASH_FLAGS = (b"\\trash", b"\\junk")
ID_RE = re.compile(r"(\d{1,10})-(\d{1,10})")
_LIST_RE = re.compile(rb'\((?P<flags>[^)]*)\)\s+(?:"(?P<sep>(?:[^"\\]|\\.)?)"|NIL)\s+(?P<name>.+)', re.DOTALL)


class MailError(Exception):
    """Something the mailbox refused or that went wrong. The text is fixed and safe to show."""


@dataclass(frozen=True)
class Account:
    name: str                          # how the tools call it
    host: str
    user: str
    password_file: Path
    address: str                       # the From of a draft
    folders: tuple[str, ...] = ("INBOX",)   # the folders the tools may read and move between
    drafts: str = ""                   # the drafts folder; "" = the one the server marks as \Drafts
    port: int = 993
    clients: tuple[str, ...] = ()      # the chat clients that may use this mailbox through the tools
    link: str = ""                     # "message": the tools add a message:// link to a mail


@dataclass(frozen=True)
class Header:
    id: str                            # "<uidvalidity>-<uid>"
    raw: bytes                         # the header block as fetched
    seen: bool
    size: int


def encode_folder(name: str) -> str:
    """A folder name in IMAP's modified UTF-7 (RFC 3501 5.1.3), which is how 'Entwürfe' goes over the wire."""
    out, pending = [], []

    def flush():
        if pending:
            raw = "".join(pending).encode("utf-16-be")
            out.append("&" + base64.b64encode(raw).decode("ascii").rstrip("=").replace("/", ",") + "-")
            pending.clear()

    for ch in name:
        if 0x20 <= ord(ch) <= 0x7e:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            pending.append(ch)
    flush()
    return "".join(out)


def decode_folder(wire: str) -> str:
    def part(m: re.Match) -> str:
        if not m.group(1):
            return "&"
        data = m.group(1).replace(",", "/")
        try:
            return base64.b64decode(data + "=" * (-len(data) % 4)).decode("utf-16-be")
        except (ValueError, UnicodeDecodeError):
            return m.group(0)
    return re.sub(r"&([A-Za-z0-9+,]*)-", part, wire)


def _quote(name: str) -> str:
    wire = encode_folder(name)
    if any(ord(ch) < 0x20 or ord(ch) > 0x7e for ch in wire):
        raise MailError("folder name not allowed")
    return '"' + wire.replace("\\", "\\\\").replace('"', '\\"') + '"'


def is_trash(name: str, separator: str = "/") -> bool:
    parts = re.split(r"[/.]" if separator in "/." else re.escape(separator), name.strip())
    return any(part.strip().lower() in TRASH_NAMES for part in parts)   # also a folder inside the trash


def _connect(account: Account):
    context = ssl.create_default_context()
    return imaplib.IMAP4_SSL(account.host, account.port, ssl_context=context, timeout=TIMEOUT)


class Mailbox:
    """One account. `connect(account)` returns something that behaves like imaplib.IMAP4_SSL (tests pass a fake)."""

    def __init__(self, account: Account, connect: Callable[[Account], object] | None = None):
        self.account, self._connect = account, connect or _connect

    # --- the connection ---

    def _session(self):
        try:
            password = self.account.password_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            raise MailError("the password file of this mailbox cannot be read") from None
        if not password:
            raise MailError("the password file of this mailbox is empty")
        try:
            conn = self._connect(self.account)
        except (OSError, imaplib.IMAP4.error, ssl.SSLError):
            raise MailError("the mail server cannot be reached") from None
        try:
            conn.login(self.account.user, password)
        except (OSError, imaplib.IMAP4.error):
            self._close(conn)
            raise MailError("the mail server refused the sign-in") from None
        except ValueError:   # imaplib sends ASCII only: a password with other characters cannot be sent this way
            self._close(conn)
            raise MailError("the password of this mailbox has characters the sign-in cannot send") from None
        return conn

    @staticmethod
    def _close(conn) -> None:
        try:
            conn.logout()
        except Exception:
            pass

    def _run(self, work):
        conn = self._session()
        try:
            return work(conn)
        except MailError:
            raise
        except (OSError, imaplib.IMAP4.error, ValueError, IndexError):
            raise MailError("the mail server answered in a way that was not expected") from None
        finally:
            self._close(conn)

    @staticmethod
    def _ok(answer, what: str):
        status, data = answer
        if status != "OK":
            raise MailError(what)
        return data

    def _select(self, conn, folder: str, readonly: bool) -> int:
        self._ok(conn.select(_quote(folder), readonly=readonly), "this folder cannot be opened")
        status, data = conn.response("UIDVALIDITY")
        try:
            return int(data[0])
        except (TypeError, ValueError, IndexError):
            raise MailError("the mail server did not name the folder's validity") from None

    def _uid(self, conn, folder: str, ident: str, readonly: bool) -> str:
        m = ID_RE.fullmatch(ident or "")
        if not m:
            raise MailError("this is not the id of a mail")
        if int(m.group(1)) != self._select(conn, folder, readonly):
            raise MailError("this id is out of date: list the folder again")
        return m.group(2)

    # --- what the tools need ---

    def folders(self) -> list[tuple[str, tuple[str, ...], str]]:
        """Every folder of the account as (name, flags, separator)."""
        def work(conn):
            out = []
            for line in self._ok(conn.list(), "the folders cannot be listed"):
                if not isinstance(line, bytes) or not (m := _LIST_RE.match(line)):
                    continue
                name = m.group("name").strip()
                if name.startswith(b'"') and name.endswith(b'"'):
                    name = name[1:-1].replace(b'\\"', b'"').replace(b"\\\\", b"\\")
                flags = tuple(f.decode("ascii", "replace").lower() for f in m.group("flags").split())
                out.append((decode_folder(name.decode("ascii", "replace")), flags, (m.group("sep") or b"/").decode("ascii")))
            return out
        return self._run(work)

    def list(self, folder: str, limit: int = 10) -> list[Header]:
        """The newest mails of a folder, newest first. Nothing is marked as read."""
        limit = max(1, min(int(limit), MAX_LIST))

        def work(conn):
            validity = self._select(conn, folder, readonly=True)
            found = self._ok(conn.uid("SEARCH", None, "ALL"), "the folder cannot be searched")
            uids = [u for u in (found[0] or b"").split() if u.isdigit()][-limit:]
            if not uids:
                return []
            data = self._ok(conn.uid("FETCH", b",".join(uids).decode("ascii"),
                                     "(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])"),
                            "the mails cannot be fetched")
            out = []
            for i, item in enumerate(data):
                if not (isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], bytes)):
                    continue
                # a server may name UID, FLAGS and the size before the header block or after it
                after = data[i + 1] if i + 1 < len(data) and isinstance(data[i + 1], bytes) else b""
                meta = item[0] + b" " + after
                uid, size = re.search(rb"UID (\d+)", meta), re.search(rb"RFC822\.SIZE (\d+)", meta)
                if not uid:
                    continue
                out.append(Header(id=f"{validity}-{int(uid.group(1))}", raw=item[1] or b"",
                                  seen=b"\\Seen" in meta, size=int(size.group(1)) if size else 0))
            return sorted(out, key=lambda h: int(h.id.split("-")[1]), reverse=True)
        return self._run(work)

    def fetch(self, folder: str, ident: str) -> bytes:
        """The raw mail, at most MAX_FETCH bytes of it. It is not marked as read."""
        def work(conn):
            uid = self._uid(conn, folder, ident, readonly=True)
            data = self._ok(conn.uid("FETCH", uid, f"(BODY.PEEK[]<0.{MAX_FETCH}>)"), "the mail cannot be fetched")
            for item in data:
                if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], bytes):
                    return item[1][:MAX_FETCH]
            raise MailError("there is no mail with this id in the folder")
        return self._run(work)

    def move(self, folder: str, ident: str, target: str) -> None:
        """Move one mail into another folder. Refused for a trash folder and when the server cannot move."""
        if is_trash(target):
            raise MailError("a mail is never moved into a trash folder")

        def work(conn):
            status, data = conn.list('""', _quote(target))
            lines = [line for line in (data or []) if isinstance(line, bytes)]
            if status != "OK" or not lines:
                raise MailError("the target folder does not exist")
            for line in lines:
                m = _LIST_RE.match(line)
                if m and any(flag in m.group("flags").lower() for flag in TRASH_FLAGS):
                    raise MailError("a mail is never moved into a trash folder")
            caps = self._ok(conn.capability(), "the mail server did not say what it can do")
            if b"MOVE" not in b" ".join(c for c in caps if isinstance(c, bytes)).upper().split():
                raise MailError("this mail server cannot move mails without deleting them")
            uid = self._uid(conn, folder, ident, readonly=False)
            found = self._ok(conn.uid("FETCH", uid, "(UID)"), "the mail cannot be fetched")
            if not any(isinstance(item, bytes) and re.search(rb"UID \d+", item) for item in found):
                raise MailError("there is no mail with this id in the folder")
            self._ok(conn.uid("MOVE", uid, _quote(target)), "the mail server refused to move the mail")
        self._run(work)

    def drafts_folder(self) -> str:
        """The folder a draft goes into: the configured one, or the one the server marks as \\Drafts."""
        if self.account.drafts:
            return self.account.drafts
        for name, flags, _ in self.folders():
            if "\\drafts" in flags:
                return name
        raise MailError("the mail server names no drafts folder: set one in the config")

    def append_draft(self, message: bytes) -> str:
        """Put a finished message into the drafts folder, marked as a draft. Returns the folder's name."""
        if len(message) > MAX_DRAFT:
            raise MailError("the draft is too long")
        folder = self.drafts_folder()
        if is_trash(folder):
            raise MailError("the drafts folder is a trash folder")

        def work(conn):
            self._ok(conn.append(_quote(folder), "(\\Draft \\Seen)", None, message), "the mail server refused the draft")
            return folder
        return self._run(work)
