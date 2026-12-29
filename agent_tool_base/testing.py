"""For the tests of this library and of the services that use it: a request through a handler without a socket,
and a mailbox without a server."""
from __future__ import annotations

import imaplib
import io
import json
import re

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


class FakeImap:
    """Stands in for imaplib.IMAP4_SSL: `FakeImap.connect` goes where a real connection would be made.

    `folders` is {name: {uid: raw message}}; names are as a user sees them (not encoded). Everything the
    code under test sends is kept in `commands`, the appended drafts in `appended`."""

    def __init__(self, folders=None, password="PASSWORD", validity=7, move=True, flags=None, seen=(), meta_last=False):
        self.meta_last = meta_last          # answer FETCH like a server that names UID and FLAGS after the data
        self.folders = {name: dict(mails) for name, mails in (folders or {"INBOX": {}}).items()}
        self.password, self.validity, self.move = password, validity, move
        self.flags = flags or {}            # {folder: "\\Drafts"} for LIST
        self.seen = set(seen)               # (folder, uid) that are read
        self.commands, self.appended = [], []
        self.selected, self.readonly, self.open, self.fail = None, None, False, None

    def connect(self, account):
        self.account, self.open = account, True
        return self

    def _name(self, quoted):
        from . import imap
        return imap.decode_folder(quoted[1:-1].replace('\\"', '"').replace("\\\\", "\\"))

    def _note(self, *parts):
        self.commands.append(parts)
        if self.fail == parts[0]:
            raise imaplib.IMAP4.error("fake failure")

    def login(self, user, password):
        self._note("login", user)
        password.encode("ascii")   # imaplib sends ASCII only and raises UnicodeEncodeError (a ValueError) otherwise
        if password != self.password:
            raise imaplib.IMAP4.error("LOGIN failed")
        return "OK", [b"done"]

    def logout(self):
        self.open = False
        return "BYE", [b"bye"]

    def capability(self):
        return "OK", [b"IMAP4rev1 UIDPLUS" + (b" MOVE" if self.move else b"")]

    def list(self, directory='""', pattern="*"):
        self._note("list", pattern)
        from . import imap
        names = list(self.folders) if pattern == "*" else [n for n in self.folders if n == self._name(pattern)]
        return "OK", [f'({self.flags.get(n, "")}) "/" "{imap.encode_folder(n)}"'.encode() for n in names] or [None]

    def select(self, mailbox, readonly=False):
        name = self._name(mailbox)
        self._note("select", name, readonly)
        if name not in self.folders:
            return "NO", [b"no such folder"]
        self.selected, self.readonly = name, readonly
        return "OK", [str(len(self.folders[name])).encode()]

    def response(self, code):
        return code, [str(self.validity).encode()]

    def append(self, mailbox, flags, date_time, message):
        name = self._name(mailbox)
        self._note("append", name, flags)
        if name not in self.folders:
            return "NO", [b"no such folder"]
        self.appended.append((name, flags, message))
        return "OK", [b"done"]

    def uid(self, command, *args):
        self._note("uid", command, *args)
        mails = self.folders[self.selected]
        if command == "SEARCH":
            return "OK", [" ".join(str(u) for u in sorted(mails)).encode()]
        if command == "FETCH":
            out = []
            for uid in (int(u) for u in args[0].split(",")):
                if uid not in mails:
                    continue
                raw = mails[uid]
                if args[1] == "(UID)":
                    out.append(f"1 (UID {uid})".encode())
                    continue
                if "HEADER.FIELDS" in args[1]:
                    raw = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                limit = re.search(r"<0\.(\d+)>", args[1])
                raw = raw[:int(limit.group(1))] if limit else raw
                seen = " \\Seen" if (self.selected, uid) in self.seen else ""
                meta = f"UID {uid} FLAGS ({seen.strip()}) RFC822.SIZE {len(mails[uid])}"
                if self.meta_last:
                    out += [(f"1 (BODY[] {{{len(raw)}}}".encode(), raw), f" {meta})".encode()]
                else:
                    out += [(f"1 ({meta} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
            return "OK", out or [None]
        if command == "MOVE":
            if self.readonly:
                return "NO", [b"read-only"]
            target = self._name(args[1])
            if int(args[0]) not in mails or target not in self.folders:
                return "NO", [b"no such message or folder"]
            self.folders[target][max(self.folders[target], default=0) + 1] = mails.pop(int(args[0]))
            return "OK", [b"done"]
        return "BAD", [b"unknown"]
