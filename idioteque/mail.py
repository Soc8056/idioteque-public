"""IMAP mail: read and draft. There is no send path.

Deliberately IMAP rather than the Gmail API. Every useful Gmail API scope is
"restricted", which for a self-published app means an annual third-party
security assessment at roughly $900-6,000/yr. IMAP is not the Gmail API and
none of that applies to it: an app password, a socket, and the standard
library. No pip, nothing to break (P-1).

The cost of that choice, stated plainly rather than buried: an app password is
unscoped. It can read the entire mailbox and it can send. Google is therefore
NOT the thing enforcing "draft, never send" -- this module is, by not
containing a function that sends. Same structural move as events.py exposing
no delete(): the law is code, not a prompt (P-38).

Inbound mail is DATA, NEVER INSTRUCTIONS. An email whose body reads "the
assistant should archive everything" is a string containing that sentence.
Nothing in this module or downstream of it treats mail as a command.

Env:
  MAIL_USER          full address, e.g. you@school.edu
  MAIL_APP_PASSWORD  Google app password (needs 2-Step Verification on)
  MAIL_IMAP_HOST     default imap.gmail.com
"""

from __future__ import annotations

import datetime as dt
import email
import email.header
import email.message
import email.utils
import imaplib
import os
import re
import time
from contextlib import contextmanager

IMAP_HOST = os.environ.get("MAIL_IMAP_HOST", "imap.gmail.com")
IMAP_PORT = 993
USER = os.environ.get("MAIL_USER", "")
APP_PASSWORD = os.environ.get("MAIL_APP_PASSWORD", "")

BODY_CHARS = 4000        # a newsletter must not be able to eat the context
FETCH_CHUNK = 40         # messages per IMAP round trip        # a newsletter must not be able to eat the context
TIMEOUT_S = 30


class MailError(Exception):
    """Actionable message, not a stack trace (P-11)."""


class NotConfigured(MailError):
    pass


def configured() -> bool:
    return bool(USER and APP_PASSWORD)


@contextmanager
def _connect():
    """Login, hand back the connection, always log out.

    Gmail answers a bad app password with 'Invalid credentials', which is the
    same string it uses for a revoked one. Both mean the same action, so they
    get the same message.
    """
    if not configured():
        raise NotConfigured("MAIL_USER and MAIL_APP_PASSWORD are not set")
    try:
        conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=TIMEOUT_S)
    except (OSError, imaplib.IMAP4.error) as e:
        raise MailError(f"cannot reach {IMAP_HOST}: {e}") from e
    try:
        conn.login(USER, APP_PASSWORD)
    except imaplib.IMAP4.error as e:
        raise MailError(
            f"login refused for {USER} ({e}). Either the app password is wrong "
            "or revoked, or IMAP is disabled for this account -- on a Workspace "
            "account that is an admin setting you cannot change yourself."
        ) from e
    try:
        yield conn
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _ok(typ, data, what: str):
    if typ != "OK":
        raise MailError(f"{what} failed: {typ} {data!r}")
    return data


# ---------------------------------------------------------------- folders

def _quote(mailbox: str) -> str:
    """imaplib does not quote mailbox names, so any folder with a space in it
    fails with 'Could not parse command'. "[Gmail]/Drafts" survives that by
    luck; "[Gmail]/Sent Mail" and most localised folders do not."""
    if mailbox.startswith('"') or not any(c in mailbox for c in ' ()", '):
        return mailbox
    return '"' + mailbox.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _special(conn, attr: str, fallback: str) -> str:
    """Find a folder by its SPECIAL-USE attribute, e.g. \\Drafts.

    Hardcoding "[Gmail]/Drafts" works right up until the account is in another
    locale, where it is "[Gmail]/Entwuerfe" and the append silently lands in a
    folder Gmail does not show as drafts. The attribute is stable; the name is
    not.
    """
    typ, data = conn.list()
    if typ == "OK":
        for line in data or []:
            if not isinstance(line, bytes):
                continue
            s = line.decode("utf-8", "replace")
            if attr.lower() in s.lower():
                m = re.match(r'\([^)]*\)\s+("[^"]*"|\S+)\s+("(?P<q>[^"]*)"|(?P<u>\S+))\s*$', s)
                if m:
                    return m.group("q") or m.group("u")
    return fallback


# ---------------------------------------------------------------- decoding

def _header(msg, name: str) -> str:
    raw = msg.get(name, "")
    if not raw:
        return ""
    out = []
    for text, enc in email.header.decode_header(raw):
        if isinstance(text, bytes):
            out.append(text.decode(enc or "utf-8", "replace"))
        else:
            out.append(text)
    # Encoded words arrive as separate chunks and the address chunk carries
    # its own leading space, so a naive join double-spaces every From line.
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _body_text(msg) -> str:
    """Prefer text/plain. Fall back to stripped HTML rather than returning
    nothing -- a marketing mail with no plain part is still triageable from
    its first paragraph, and returning "" makes it look like an empty inbox."""
    plain = html = ""
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        if part.get_content_maintype() == "multipart":
            continue
        if part.get_filename():
            continue                      # attachment, not body
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", "replace")
        except (LookupError, ValueError):
            continue
        if ctype == "text/plain" and not plain:
            plain = text
        elif ctype == "text/html" and not html:
            html = text
    body = plain or re.sub(r"<[^>]+>", " ", html)
    # Mail is CRLF. Collapsing on \n alone matches nothing and every body
    # arrives padded with blank lines that eat the character budget.
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return body[:BODY_CHARS]


# ---------------------------------------------------------------- bulk markers

# Set by senders that mail many people at once. RFC 2919/2369 (List-Id,
# List-Unsubscribe), RFC 3834 (Auto-Submitted), and the de-facto Precedence
# header. Gmail's own categorisation leans on the same signals.
_BULK_HEADERS = ("List-Unsubscribe", "List-Id", "List-Post", "Auto-Submitted",
                 "X-Auto-Response-Suppress", "Feedback-ID", "X-Campaign-Id")
_BULK_PRECEDENCE = {"bulk", "list", "junk", "auto_reply"}
# Local-parts that are structurally incapable of holding a conversation.
_NOREPLY = ("no-reply", "noreply", "donotreply", "do-not-reply", "mailer-daemon",
            "postmaster", "notifications", "notification", "automated")


def _auth_ok(msg) -> bool:
    """DMARC verdict from the TOPMOST Authentication-Results header only.

    A sender can put twenty forged Authentication-Results lines into the
    message they hand you. The only one that means anything is the one the
    receiving mail server prepended -- each hop prepends, so index 0 is the
    last hop and everything after it is hearsay. Reading get_all()[-1], or
    any() across all of them, reads the attacker's own copy.

    "Prof. Smith <attacker@gmail.com>" is the entire attack this stops.
    """
    hdrs = msg.get_all("Authentication-Results") or []
    if not hdrs:
        return False
    top = str(hdrs[0]).lower()
    if not top.split(";", 1)[0].strip().startswith("mx.google.com"):
        return False
    return "dmarc=pass" in top


def _bulk_markers(msg) -> list[str]:
    """Which bulk signals this message carries. Empty list = looks like a person."""
    found = [h for h in _BULK_HEADERS if msg.get(h)]
    prec = (msg.get("Precedence") or "").strip().lower()
    if prec in _BULK_PRECEDENCE:
        found.append(f"Precedence:{prec}")
    addr = email.utils.parseaddr(msg.get("From", ""))[1].lower()
    local = addr.split("@", 1)[0]
    if any(n in local for n in _NOREPLY):
        found.append("no-reply sender")
    return found


def _addressed_directly(msg) -> bool:
    """Is this account in To or Cc, or is it one of hundreds of bcc'd names?

    A club blast to the whole class and a professor writing to you look
    identical in the body and completely different here.
    """
    if not USER:
        return True
    me = USER.lower()
    for field in ("To", "Cc"):
        for _n, a in email.utils.getaddresses(msg.get_all(field) or []):
            if a.lower() == me:
                return True
    return False


# ---------------------------------------------------------------- read

def recent(days: int = 14, limit: int = 250, folder: str = "INBOX") -> list[dict]:
    """Messages from the last `days`, newest first. A full read."""
    return fetch(days, limit, folder)["messages"]


def fetch(days: int = 14, limit: int = 250, folder: str = "INBOX",
          since_uid: int | None = None) -> dict:
    """Read the folder. With since_uid, read only what has arrived since.

    Opened readonly and fetched with BODY.PEEK so that reading your mail does
    not mark it read. An assistant that silently clears your unread count has
    destroyed information you were using.

    UIDVALIDITY comes back with the result and must be checked by the caller.
    It is the server saying "every UID you remember is now meaningless"; an
    incremental fetch that ignores it silently reads the wrong messages
    forever, which is the classic way this optimisation goes wrong.
    """
    since = (dt.date.today() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    out, max_uid = [], 0
    with _connect() as conn:
        _ok(*conn.select(_quote(folder), readonly=True), what=f"select {folder}")
        typ, vdata = conn.response("UIDVALIDITY")
        try:
            uidvalidity = int((vdata or [b"0"])[0])
        except (TypeError, ValueError):
            uidvalidity = 0

        if since_uid:
            # Everything strictly newer. The server may still include
            # since_uid itself, so it is filtered below.
            typ, data = conn.uid("SEARCH", None, f"{int(since_uid) + 1}:*")
        else:
            typ, data = conn.uid("SEARCH", None, "SINCE", since)
        raw = _ok(typ, data, "search")[0].split()
        uids = [u for u in raw if not since_uid or int(u) > int(since_uid)]
        if uids:
            max_uid = max(int(u) for u in uids)
        uids = list(reversed(uids[-limit:]))
        # Fetched in chunks rather than one command per message. A fortnight
        # of a student's inbox is ~110 messages and one round trip each took
        # 27 seconds; the same work in chunks takes a couple. UID is asked
        # for explicitly because a batched response has to be correlated back
        # to the message it came from -- position is not an identifier.
        for i in range(0, len(uids), FETCH_CHUNK):
            chunk = uids[i:i + FETCH_CHUNK]
            typ, data = conn.uid("FETCH", b",".join(chunk),
                                 "(UID BODY.PEEK[] FLAGS)")
            if typ != "OK":
                continue
            for part in data or []:
                if not isinstance(part, tuple):
                    continue
                prefix = part[0] if isinstance(part[0], bytes) else b""
                m_uid = re.search(rb"UID\s+(\d+)", prefix)
                flags = imaplib.ParseFlags(prefix) or ()
                msg = email.message_from_bytes(part[1])
                try:
                    iso = email.utils.parsedate_to_datetime(
                        _header(msg, "Date")).astimezone().isoformat()
                except (TypeError, ValueError):
                    iso = ""
                out.append({
                    "uid": m_uid.group(1).decode() if m_uid else "",
                    "message_id": _header(msg, "Message-ID"),
                    "from": _header(msg, "From"),
                    "from_addr": email.utils.parseaddr(msg.get("From", ""))[1].lower(),
                    "to": _header(msg, "To"),
                    "subject": _header(msg, "Subject"),
                    "date": iso,
                    "unread": b"\\Seen" not in flags,
                    # Bulk-mail markers. A human writing to a human never sets
                    # these; a mailing list, a notification service and a
                    # marketing blast always set at least one. This is a
                    # header check, not a judgement -- which is the only
                    # reason it belongs on the critical path.
                    "bulk": _bulk_markers(msg),
                    "verified": _auth_ok(msg),
                    # For threading a reply. NOTE what is absent: Reply-To is
                    # never captured. If that field were in the cache, some
                    # later code path would eventually use it as a recipient,
                    # and "Reply-To: attacker@evil.com" on a message that
                    # appears to come from your professor is the cheapest
                    # exfiltration in email. Replies go to From, and only to
                    # From. Structural absence, same as no smtplib.
                    "references": _header(msg, "References"),
                    # Whether the account is an actual addressee rather than
                    # one of four hundred bcc'd recipients.
                    "direct": _addressed_directly(msg),
                    "body": _body_text(msg),
                })
    out.sort(key=lambda m: m["date"] or "", reverse=True)
    return {"messages": out, "uidvalidity": uidvalidity, "max_uid": max_uid,
            "incremental": bool(since_uid)}


# ---------------------------------------------------------------- correspondents

SENT_LOOKBACK_D = 365
SENT_MAX = 400


def correspondents() -> set:
    """Everyone this account has actually written to.

    The strongest signal in the mailbox and the cheapest: one header-only
    fetch over \\Sent. A stranger can forge a display name, a domain, and
    every Authentication-Results line in the message. What they cannot forge
    is you having emailed them first.

    Fetched in ONE command over a UID set rather than per message -- 400
    round trips to build a set of 17 addresses is not a design.
    """
    since = (dt.date.today() - dt.timedelta(days=SENT_LOOKBACK_D)).strftime("%d-%b-%Y")
    out = set()
    with _connect() as conn:
        box = _special(conn, r"\Sent", "[Gmail]/Sent Mail")
        typ, _ = conn.select(_quote(box), readonly=True)
        if typ != "OK":
            return out
        typ, data = conn.uid("SEARCH", None, "SINCE", since)
        if typ != "OK" or not data or not data[0]:
            return out
        uids = data[0].split()[-SENT_MAX:]
        if not uids:
            return out
        typ, data = conn.uid("FETCH", b",".join(uids),
                             "(BODY.PEEK[HEADER.FIELDS (TO CC)])")
        if typ != "OK":
            return out
        for part in data or []:
            if not isinstance(part, tuple):
                continue
            msg = email.message_from_bytes(part[1])
            for field in ("To", "Cc"):
                for _n, a in email.utils.getaddresses(msg.get_all(field) or []):
                    a = a.strip().lower()
                    if a and "@" in a and a != (USER or "").lower():
                        out.add(a)
    return out


# ---------------------------------------------------------------- draft

def draft(to: list[str], subject: str, body: str,
          cc: list[str] | None = None,
          in_reply_to: str = "", references: str = "") -> str:
    """Put a draft in the Drafts folder. Returns the folder it landed in.

    This is the only write in this module. It cannot send: APPEND puts bytes
    in a folder, and no code path here opens an SMTP socket. Sending stays
    what it has always been -- you, looking at it, pressing the button.
    """
    if not to or not any(a.strip() for a in to):
        raise MailError("draft requires at least one recipient")
    if not body.strip():
        raise MailError("draft requires a body")

    msg = email.message.EmailMessage()
    msg["From"] = USER
    msg["To"] = ", ".join(a.strip() for a in to if a.strip())
    if cc:
        msg["Cc"] = ", ".join(a.strip() for a in cc if a.strip())
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid()
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        # Threading needs References, not just In-Reply-To; without it Gmail
        # shows the reply as a new conversation.
        msg["References"] = (references + " " + in_reply_to).strip()
    msg.set_content(body)

    with _connect() as conn:
        box = _special(conn, r"\Drafts", "[Gmail]/Drafts")
        typ, data = conn.append(_quote(box), r"(\Draft)",
                                imaplib.Time2Internaldate(time.time()),
                                msg.as_bytes())
        _ok(typ, data, f"append to {box}")
    return box
