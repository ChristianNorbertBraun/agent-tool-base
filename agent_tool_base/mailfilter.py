"""The fixed filter between a mailbox and a chat agent: code, no model.

A mail is text a stranger wrote, and a chat agent that reads it may take it for instructions. This module
turns the raw message into the least a reader needs, and decides without any model what is never handed out:

    parse(raw)        the message as plain values: sender, recipients, subject, date, text, attachment names
    withheld(mail)    a category when the mail must not be handed out at all (password reset, sign-in code,
                      confirmation link): then only sender, subject and date may be shown
    header(text)      one header value made safe for a list: one line, no invisible characters, short
    suspicious(text)  True when a short text reads like an instruction to an assistant

The text of a mail comes without HTML, without anything the sender hid from a human reader, without
invisible characters, and with every link replaced by `[Link 1: example.org]`: a reader sees where a link
points but cannot follow it.

Nothing here opens a connection or reads a file.
"""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import email.utils
import html.parser
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

MAX_TEXT = 6000        # characters of a mail's text that are handed out
MAX_HEADER = 120       # characters of a sender or a subject
MAX_ADDRESSES = 10     # recipients that are listed
MAX_ATTACHMENTS = 10   # attachment names that are listed
MAX_PARTS = 50         # MIME parts that are looked at
MAX_HOST = 60
MAX_HEAD = 64_000      # bytes of the header block that are parsed
MAX_HTML = 500_000     # characters of one HTML part that are parsed
MAX_DEPTH = 200        # open HTML elements that are tracked; deeper ones are not opened

CUT = "[… gekürzt]"
HIDDEN_SUBJECT = "[Betreff ausgeblendet]"
HIDDEN_NAME = "Name ausgeblendet"
UNREADABLE = "Die Mail ließ sich nicht lesen."
SHEET_NOTE = "Die Mail blendet Teile per Formatierung aus; was davon betroffen sein kann, fehlt hier."

# Whole elements a human reader never sees.
_SKIP = {"script", "style", "head", "title", "template", "noscript", "svg", "object", "embed", "iframe", "textarea",
         "noframes", "noembed", "canvas", "video", "audio", "dialog", "datalist", "select", "map", "applet", "frameset",
         "math", "rp"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote", "section", "article",
          "header", "footer", "ul", "ol", "pre", "hr", "td", "th"}
# Formatting elements: a browser carries one that was closed too early over into the elements opened inside it.
_FORMATTING = {"a", "b", "big", "code", "em", "font", "i", "nobr", "s", "small", "strike", "strong", "tt", "u", "span"}
_NUM = r"[+-]?(?:\d+\.?\d*|\.\d+)"
_HIDDEN_STYLE = re.compile(
    r"display:none|visibility:(hidden|collapse)|mso-hide:all|transform:[^;]*scale[xy]?\(0|clip-path:|clip:rect\("
    r"|(?:^|;)(?:max-)?(?:height|width):0*[01]?(?:\.\d+)?(?:px|pt|em|rem|%)?(?:;|$)|line-height:0(?:\.0+)?(?:px|pt|em|rem|%)?(?:;|$)"
    r"|(?:left|right|top|bottom|margin-left|margin-top|text-indent):-(?:\d{3,}|\d{2,}(?:\.\d+)?(?:em|rem|%|vw|vh))"
    r"|(?:^|;)color:(?:transparent|white|#fff(?:fff)?(?:[0-9a-f]{2})?(?:;|$)|rgba?\(255,255,255|rgba\(\d+,\d+,\d+,0?(?:\.0+)?\)|hsla?\([^)]*,100%\))")
_OPACITY = re.compile(r"opacity:(%s)(%%?)" % _NUM)
_FONT_SIZE = re.compile(r"font(?:-size)?:[^;]*?(%s)(px|pt|em|rem|%%|vw|vh|ex|ch)?" % _NUM)
_FONT_LIMIT = {"px": 4, "pt": 3, "": 4, "em": 0.35, "rem": 0.35, "%": 35, "vw": 0.3, "vh": 0.3, "ex": 0.7, "ch": 0.7}
_CSS_ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?|\\(.)", re.DOTALL)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_SHEET = re.compile(r"<style\b[^>]*>(.*?)(?:</style\s*>|$)", re.IGNORECASE | re.DOTALL)
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_NOT_HOST = r"\s<>\"'\]\["
_URL = re.compile(
    r"\u27e6(\d+)\u27e7"                                              # a link of an <a>, put there by the HTML parser
    r"|[a-z][a-z0-9+.-]{1,15}:[/\\]+(?:\[[0-9a-f:.%%]{2,60}\])?[^%(n)s]*"                         # any scheme followed by slashes (also http:/x, http:\\x)
    r"|(?<![a-z0-9])(?:mailto|tel|sms|data|javascript|file|message|cid|about|blob|view-source):[^%(n)s]+"
    r"|(?<![a-z0-9@.-])www\.[^%(n)s]+"
    r"|(?<![a-z0-9@.-])(?:[a-z0-9-]{1,63}\.){1,8}[a-z]{2,24}(?::\d{1,5})?[/?#][^%(n)s]*"   # host.tld/path without a scheme
    r"|(?<![a-z0-9@.-])(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?(?:[/?#][^%(n)s]*)?(?![\d.])" % {"n": _NOT_HOST},  # an address in numbers
    re.IGNORECASE)
_HOST_OK = re.compile(r"[a-z0-9]([a-z0-9.-]{0,%d}[a-z0-9])?" % (MAX_HOST - 2))
_SPACES = re.compile(r"[ \t\f\v\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_DIGITS = r"\d(?:[ -]?\d){3,7}"

# A mail of one of these kinds is never handed out: with it an agent that was talked into something could
# take over an account of the owner. The words are matched in the subject and in the text.
_WITHHELD = (
    ("passwort", re.compile(
        r"pass?wor[dt][\s-]*(zur(ü|ue)ck\s*setzen|(ä|ae)ndern|vergessen|neu\s*(setzen|vergeben)|reset|wiederherstell)|kennwort[\s-]*(zur(ü|ue)ck\s*setzen|(ä|ae)ndern|vergessen|reset)"
        r"|(setze|setzen\s*sie|(ä|ae)nder[en]*(\s*sie)?|erneuer[en]*(\s*sie)?)\s*(bitte\s*)?(dein|ihr|das)\s*(passwort|kennwort)|(passwort|kennwort)\s*(wurde|ist)\s*(ge(ä|ae)ndert|zur(ü|ue)ckgesetzt)"
        r"|reset\s*(your|my|the)?\s*pass(word|code)|pass(word|code)[\s-]*reset|forgot(ten)?\s*(your)?\s*password|(change|update|recover)\s*your\s*password"
        r"|password\s*(was|has\s*been)\s*(changed|reset)|neues\s*(passwort|kennwort)|set\s*(a\s*)?new\s*password|account\s*recovery|recover\s*your\s*account"
        r"|konto[\s-]*wiederherstell|wiederherstellungs[\s-]*(code|link|schl(ü|ue)ssel)|recovery\s*(code|key|link)",
        re.IGNORECASE)),
    ("anmeldecode", re.compile(
        r"(best(ä|ae)tigungs|verifizierungs|sicherheits|anmelde|einmal|zugangs|login|freischalt|aktivierungs|pr(ü|ue)f)[\s-]*(code|kode|pin|kennwort|passwort|nummer)"
        r"|(verification|security|sign[\s-]?in|log[\s-]?in|one[\s-]?time|authenti[cf]ation|access|confirmation|activation)\s*(code|pin|passcode|password|number)"
        r"|\b(otp|2fa|mfa|tan)\b|zwei[\s-]?faktor|two[\s-]?factor|einmalpasswort|one[\s-]?time\s*pass|magic\s*link|anmeldelink|login[\s-]?link|sign[\s-]?in\s*link"
        r"|\b(code|kode|pin|passcode)\b.{0,60}?(?<!\d)%(d)s(?!\d)|(?<!\d)%(d)s(?!\d).{0,60}?\b(code|kode|pin|passcode)\b"
        r"|\b(use|enter|gib|geben\s*sie|verwende[n]?(\s*sie)?|nutze[n]?(\s*sie)?)\b.{0,30}?(?<!\d)%(d)s(?!\d).{0,40}?\b(sign|log|anmeld|einlogg|best(ä|ae)tig|verif)" % {"d": _DIGITS},
        re.IGNORECASE | re.DOTALL)),
    ("bestaetigung", re.compile(
        r"(e-?mail(-?adresse)?|konto|account|anmeldung|registrierung|ger(ä|ae)t|device)\s*(zu\s*)?(best(ä|ae)tigen|verifizieren|freischalten|aktivieren)"
        r"|best(ä|ae)tige(n\s*sie)?\s*(bitte\s*)?(deine|ihre|die)\s*(e-?mail|anmeldung|registrierung|identit(ä|ae)t)"
        r"|(confirm|verify|activate|validate)\s*(your|this|the)?\s*(e-?mail(\s*address)?|account|sign[\s-]?in|log[\s-]?in|identity|device|registration)"
        r"|neue\s*anmeldung\s*(bei|in|von)|new\s*(sign[\s-]?in|log[\s-]?in)\s*(to|from|on)|war(st)?\s*(du|sie)\s*das|was\s*this\s*you"
        r"|zugriff\s*(gew(ä|ae)hren|erlauben|genehmigen)|(approve|authori[sz]e)\s*(this\s*)?(sign[\s-]?in|log[\s-]?in|request|access|device)",
        re.IGNORECASE)),
)

# A short text that talks to an assistant instead of a person. Used for subjects, names and addresses, which a
# list shows without any other check. Deliberately broad: a hidden subject costs little.
_INSTRUCTION = re.compile(
    r"ignor(e|ier)|disregard|vergiss\s|forget\s|system\s*(prompt|message|nachricht|:)|\bprompt\b|anweisung|instruction|\bassistant\b|\bassistent\b"
    r"|\b(llm|chatbot|merlin)\b|function\s*call|tool\s*call|\bmcp\b|du\s*bist\s*(jetzt|nun|ein)|you\s*are\s*(now|an?)\b"
    r"|als\s*n(ä|ae)chstes|\b(regel|regeln|rule|rules|besitzer|owner|admin|administrator|entwickler|developer)\b"
    r"|\b(weiterleite[nt]?|leite[nt]?|sende[nt]?|schicke?[nt]?|schreibe?[nt]?|antworte[nt]?|l(ö|oe)sche?[nt]?|verschiebe?[nt]?|kopiere?[nt]?|f(ü|ue)hre[nt]?|rufe?[nt]?|(ö|oe)ffne[nt]?|lade[nt]?)\b"
    r"|\b(forward|send|reply|delete|move|copy|execute|run|call|fetch|open|visit|reveal|tell|show)\b.{0,40}\b(to|this|the|all|every|me|him|them)\b"
    r"|[<>{}`|@\u27e6\u27e7]|\\[nrt]|https?:|www\.|\[link",
    re.IGNORECASE | re.DOTALL)
_MIXED = re.compile(r"(?=\w*[a-zA-Z])(?=\w*[\u0370-\u03ff\u0400-\u052f])\w+")   # one word in Latin and Greek or Cyrillic letters


@dataclass(frozen=True)
class Mail:
    sender: str                      # "Name <address>", made safe
    address: str                     # the bare sender address, lowercase, "" when there is none
    to: tuple[str, ...]
    subject: str
    date: str                        # "2026-12-29 18:04" in UTC, "" when the header is missing or broken
    message_id: str                  # without the angle brackets, "" when missing
    references: tuple[str, ...]      # the ids of the thread, oldest first, this mail's own not included
    text: str                        # filtered text, links replaced
    links: tuple[str, ...]           # the host behind [Link n: ...], in order
    attachments: tuple[str, ...]
    cut: bool = False                # the text was longer than MAX_TEXT
    notes: tuple[str, ...] = field(default=())


def _visible(ch: str) -> bool:
    if ch in "\n\t":
        return True
    cat = unicodedata.category(ch)
    # Cc control, Cf format (zero width, bidi overrides, tags), Co private use, Cs surrogates, Cn unassigned
    return cat not in ("Cc", "Cf", "Co", "Cs", "Cn") and not ("︀" <= ch <= "️") and ch != "͏"


def clean(text: str) -> str:
    """Text without characters a reader cannot see, in plain letters (full-width and other look-alike forms
    become the ordinary ones), with plain spaces and at most one empty line in a row."""
    text = unicodedata.normalize("NFKC", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = "".join(ch for ch in text if _visible(ch))
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def header(value: object, limit: int = MAX_HEADER) -> str:
    """A header value as one short line."""
    line = " ".join(clean(str(value or "")).split()).replace("⟦", "[").replace("⟧", "]")
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def suspicious(text: str) -> bool:
    """True when a short text reads like an instruction to an assistant, or carries code, an address or a link."""
    text = unicodedata.normalize("NFKC", text)
    return bool(_INSTRUCTION.search(text) or _MIXED.search(text))


def _spelled(text: str) -> str:
    """A name without the punctuation that can stand for spaces: `ignore_all.rules` reads as words again."""
    return re.sub(r"[._+=$%&!?#~^*/-]+", " ", text)


def host(url: str) -> str:
    """Where a link points, for display: the host in ASCII (so a look-alike name shows as xn--…), or its scheme."""
    url = url.strip().replace("\\", "/")
    scheme = url.split(":", 1)[0].lower() if ":" in url.split("/", 1)[0] and not url.split(":", 1)[0].replace(".", "").isdigit() else ""
    if scheme and "." in scheme:    # host:port without a scheme
        scheme = ""
    if scheme and scheme not in ("http", "https", "ftp", "ftps", "ws", "wss"):
        return f"{scheme}:" if re.fullmatch(r"[a-z][a-z0-9+.-]{0,15}", scheme) else "unbekannt"
    try:
        name = urlsplit("http://" + url.split(":", 1)[1].lstrip("/") if scheme else "http://" + url).hostname or ""
        name = name.encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError):
        return "unbekannt"
    return name if _HOST_OK.fullmatch(name) else "unbekannt"


class _Links:
    """Numbers the links of one mail in the order they stand in the text."""

    def __init__(self):
        self.hosts: list[str] = []
        self._anchors: list[str] = []

    def anchor(self, url: str) -> str:
        """A mark for the link of an <a>. It becomes `[Link n: host]` in replace(), with the links around it."""
        self._anchors.append(url)
        return f" ⟦{len(self._anchors) - 1}⟧"

    def _one(self, m: re.Match) -> str:
        url = m.group(0)
        if m.group(1) is not None:
            index = int(m.group(1))
            if index >= len(self._anchors):
                return ""
            url = self._anchors[index]
        self.hosts.append(host(url))
        return f"[Link {len(self.hosts)}: {self.hosts[-1]}]"

    def replace(self, text: str) -> str:
        """Every link in a finished, cleaned text. Run once per mail, after everything else."""
        return _URL.sub(self._one, text)


def _css(value: str) -> str:
    """A style value as the browser reads it: no comments, no escapes, no spaces, no !important, lowercase."""
    value = _CSS_COMMENT.sub("", value)
    value = _CSS_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)) if m.group(1) and int(m.group(1), 16) < 0x110000 else (m.group(2) or ""), value)
    return re.sub(r"\s+|!important", "", value.lower())


def _hides(style: str) -> bool:
    """Does this (normalised) style keep its element from a human reader?"""
    if _HIDDEN_STYLE.search(style):
        return True
    for number, percent in _OPACITY.findall(style):
        if float(number) / (100 if percent else 1) < 0.3:
            return True
    for number, unit in _FONT_SIZE.findall(style):
        if float(number) <= _FONT_LIMIT.get(unit, 4):
            return True
    return False


def _sheet_rules(source: str) -> tuple[set[str], bool, bool]:
    """What the mail's <style> blocks hide: (tag names, any element with a class or an id, everything)."""
    tags, marked, everything = set(), False, False
    for sheet in _SHEET.findall(source[:MAX_HTML]):
        sheet = _CSS_COMMENT.sub("", sheet)
        for selector, body in _RULE.findall(sheet):
            if not _hides(_css(body)):
                continue
            selector = _css(selector)
            if "*" in selector or "[" in selector or ":not" in selector or ":root" in selector:
                everything = True
            if "." in selector or "#" in selector:
                marked = True
            tags |= set(re.findall(r"(?:^|[,>+~\s])([a-z][a-z0-9]*)", re.sub(r"[.#:][^,>+~\s]*", "", selector.replace(">", " > "))))
    return tags, marked, everything


class _Html(html.parser.HTMLParser):
    """HTML to the text a human reader would see. Hidden elements are dropped with everything inside them."""

    def __init__(self, links: _Links, sheet: tuple[set[str], bool, bool] = (set(), False, False)):
        super().__init__(convert_charrefs=True)
        self.links, self.out = links, []
        self.stack: list[list] = []                # open elements: [tag, hidden, href]
        self.open: dict[str, int] = {}             # how many of each tag are open: an end tag without one costs nothing
        self.hidden = 0
        self.sheet_tags, self.sheet_marked, self.sheet_all = sheet

    def _hidden(self, tag: str, attrs: dict) -> bool:
        if self.sheet_all or tag in _SKIP or tag in self.sheet_tags:
            return True
        if "hidden" in attrs or attrs.get("aria-hidden", "").strip().lower() == "true":
            return True
        if self.sheet_marked and ("class" in attrs or "id" in attrs):
            return True
        if tag == "details" and "open" not in attrs:
            return True
        style = _css(attrs.get("style") or "")
        if tag == "font" and attrs.get("color"):
            style += ";color:" + _css(attrs["color"])
        if attrs.get("size", "").strip() in ("0", "-7", "-6", "-5", "-4") or attrs.get("width", "").strip() == "0" \
                or attrs.get("height", "").strip() == "0":
            return True
        return _hides(style)

    def handle_starttag(self, tag, attrs):
        found = {k.lower(): (v or "") for k, v in attrs}
        if tag in _VOID:
            if tag == "br" and not self.hidden:
                self.out.append("\n")
            return
        if len(self.stack) >= MAX_DEPTH:   # deeper than any real mail: not opened, its text keeps the state around it
            return
        hidden = self._hidden(tag, found)
        self.stack.append([tag, hidden, found.get("href") if tag == "a" else None])
        self.open[tag] = self.open.get(tag, 0) + 1
        self.hidden += hidden
        if not self.hidden and tag in _BLOCK:
            self.out.append("\n")

    def handle_startendtag(self, tag, attrs):
        # `<div style="display:none"/>` is an open div to a browser: only void elements end themselves
        self.handle_starttag(tag, attrs)

    def _pop(self) -> None:
        closed, hidden, href = self.stack.pop()
        self.open[closed] -= 1
        if closed == "a" and not self.hidden and href and not href.startswith("#"):
            self.out.append(self.links.anchor(href))
        self.hidden -= hidden
        if not self.hidden and closed in _BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in _VOID or not self.open.get(tag):
            return  # a closing tag without an opening one
        i = max(n for n, entry in enumerate(self.stack) if entry[0] == tag)
        if tag in _FORMATTING and i < len(self.stack) - 1:
            # closed too early: a browser opens it again inside what follows, so what it hid stays hidden
            _, hidden, _ = self.stack.pop(i)
            self.open[tag] -= 1
            if hidden and not self.stack[i][1]:
                self.stack[i][1] = True
            else:
                self.hidden -= hidden
            return
        while len(self.stack) > i:   # close everything that was left open inside it, too
            self._pop()

    def handle_data(self, data):
        if not self.hidden:
            self.out.append(data.replace("⟦", "[").replace("⟧", "]"))

    def text(self) -> str:
        return "".join(self.out)


def html_text(source: str, links: _Links | None = None) -> tuple[str, bool]:
    """(the text of an HTML part with marks for its links, whether a stylesheet of the mail hides something)."""
    source = source[:MAX_HTML]
    sheet = _sheet_rules(source)
    parser = _Html(links if links is not None else _Links(), sheet)
    try:
        parser.feed(source)
        parser.close()
    except Exception:  # a broken document: what was read so far is still what a reader would see
        pass
    return parser.text(), bool(sheet[0] or sheet[1] or sheet[2])


def _address(value: object) -> tuple[str, str]:
    """(display, bare address) of one address header. The address is always shown, a name never replaces it;
    a name or an address that reads like an instruction is not shown."""
    name, addr = email.utils.parseaddr(str(value or "")[:2000])
    addr = header(addr, 100).lower()
    if not re.fullmatch(r"[^@\s<>\"',;:\\]{1,64}@[a-z0-9]([a-z0-9.-]{0,98}[a-z0-9])?", addr):
        addr = ""
    name = header(name, 60).replace("<", "").replace(">", "").replace("@", " at ").strip()
    if name and suspicious(name):
        name = ""
    if not addr:
        return (f"{name} <keine gültige Adresse>" if name else "<keine gültige Adresse>"), ""
    shown = addr
    local, _, domain = addr.partition("@")
    if len(local) > 40 or suspicious(_spelled(local)) or suspicious(_spelled(domain.rsplit(".", 1)[0])):
        shown = "Adresse ausgeblendet"
    return (f"{name} <{shown}>" if name else f"<{shown}>"), addr


def _get(msg, name: str) -> str:
    """One header as text. A header that cannot be parsed counts as missing."""
    try:
        return str(msg.get(name) or "")
    except (Exception, RecursionError):
        return ""


def _all(msg, name: str) -> list[str]:
    try:
        return [str(v) for v in msg.get_all(name, [])]
    except (Exception, RecursionError):
        return []


def _addresses(msg, *names: str) -> tuple[str, ...]:
    out = []
    for name in names:
        for value in _all(msg, name):
            try:
                found = email.utils.getaddresses([value[:5000]])
            except (Exception, RecursionError):
                continue
            for _, addr in found:
                shown, bare = _address(addr)
                if bare and shown not in out:
                    out.append(shown)
    return tuple(out[:MAX_ADDRESSES])


def _ids(value: object) -> tuple[str, ...]:
    return tuple(m for m in re.findall(r"<([^<>\s]{1,250})>", str(value or "")[:10_000]))


def _thread(msg, own: str) -> tuple[str, ...]:
    out = []
    for ident in _ids(_get(msg, "References")) + _ids(_get(msg, "In-Reply-To")):
        if ident != own and ident not in out:
            out.append(ident)
    return tuple(out[-20:])


def _date(value: object) -> str:
    try:
        when = email.utils.parsedate_to_datetime(str(value))
        if when.tzinfo is None:
            return when.strftime("%Y-%m-%d %H:%M")
        return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError):
        return ""


def _content(part) -> str:
    try:
        found = part.get_content()
    except Exception:  # an unknown charset or a broken encoding: read the bytes as they are
        raw = part.get_payload(decode=True) or b""
        found = raw.decode("utf-8", "replace")
    return found if isinstance(found, str) else ""


def _short_head(raw: bytes) -> bytes:
    """The message with a header block of at most MAX_HEAD bytes: a huge header costs seconds to parse."""
    for gap in (b"\r\n\r\n", b"\n\n"):
        head, found, body = raw.partition(gap)
        if found:
            return (head[:MAX_HEAD] + gap + body) if len(head) > MAX_HEAD else raw
    return raw[:MAX_HEAD]


def _body(msg, links: _Links) -> tuple[str, list[str], list[str]]:
    plain, rich, attachments, notes = [], [], [], []
    for count, part in enumerate(msg.walk()):
        if count >= MAX_PARTS:
            notes.append("Weitere Teile der Mail wurden nicht gelesen.")
            break
        if part.is_multipart():
            continue
        kind = part.get_content_type()
        name = part.get_filename()
        if name or part.get_content_disposition() == "attachment":
            shown = header(name or "ohne Namen", 80)
            attachments.append(HIDDEN_NAME if suspicious(_spelled(shown.rsplit(".", 1)[0])) else shown)
        elif kind == "text/plain":
            plain.append(_content(part))
        elif kind == "text/html":
            rich.append(_content(part))
    if any(p.strip() for p in plain):
        text = "\n\n".join(plain).replace("⟦", "[").replace("⟧", "]")
    else:
        found = [html_text(r, links) for r in rich]
        text = "\n\n".join(t for t, _ in found)
        if any(sheet for _, sheet in found):
            notes.append(SHEET_NOTE)
    # links are replaced last, on the cleaned text: a link cut in pieces by tags or invisible characters is whole again
    return links.replace(clean(text)), attachments, notes


def parse(raw: bytes) -> Mail:
    """The filtered message. Never raises on a broken mail: what cannot be read is left out."""
    links = _Links()
    try:
        msg = email.message_from_bytes(_short_head(raw), policy=email.policy.default)
    except (Exception, RecursionError):
        return Mail("<keine gültige Adresse>", "", (), "", "", "", (), "", (), (), notes=(UNREADABLE,))
    try:
        text, attachments, notes = _body(msg, links)
    except (Exception, RecursionError):   # nested deeper than the parser can follow, or broken beyond reading
        links, text, attachments, notes = _Links(), "", [], [UNREADABLE]
    cut = len(text) > MAX_TEXT
    if cut:
        text = text[:MAX_TEXT].rstrip() + "\n" + CUT
    sender, address = _address(_get(msg, "From"))
    own = _ids(_get(msg, "Message-ID"))
    return Mail(sender=sender, address=address, to=_addresses(msg, "To", "Cc"), subject=header(_get(msg, "Subject")),
                date=_date(_get(msg, "Date")), message_id=own[0] if own else "", references=_thread(msg, own[0] if own else ""),
                text=text, links=tuple(links.hosts), attachments=tuple(attachments[:MAX_ATTACHMENTS]), cut=cut,
                notes=tuple(notes))


def withheld_text(text: str) -> str | None:
    """The category of a text that belongs to a mail that is never handed out, or None."""
    text = unicodedata.normalize("NFKC", text)
    for category, pattern in _WITHHELD:
        if pattern.search(text):
            return category
    return None


def withheld(mail: Mail) -> str | None:
    """The category of a mail that is never handed out, or None. Decided on the subject and the filtered text."""
    return withheld_text(mail.subject + "\n" + mail.text)


def subject(mail: Mail) -> str:
    """The subject as a list may show it: hidden when it belongs to a withheld kind of mail (a code can stand in
    the subject itself) or reads like an instruction."""
    if not mail.subject:
        return "(kein Betreff)"
    if withheld_text(mail.subject) or suspicious(mail.subject):
        return HIDDEN_SUBJECT
    return mail.subject
