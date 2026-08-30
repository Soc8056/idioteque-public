"""Connectors: independent pulls, idempotent, loud about failure (CON-1..6).

Each writes ledger events + a kv status row. A connector with no credentials
skips cleanly and says so — absence of config is not an error, but it IS
reported distinctly from a failed pull (F-16).
"""

from __future__ import annotations

import datetime as dt
import html
import re
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from . import config, events, project, store


# ---------------------------------------------------------------- status

def _status(name: str, ok: bool, note: str = ""):
    with store.db() as c:
        c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (f"conn:{name}", json.dumps({
                      "ts": dt.datetime.now().astimezone().isoformat(),
                      "ok": ok, "note": note})))


def status(name: str) -> dict | None:
    with store.db() as c:
        row = c.execute("SELECT v FROM kv WHERE k=?", (f"conn:{name}",)).fetchone()
    return json.loads(row[0]) if row else None


def _kv_get(k, default=None):
    with store.db() as c:
        row = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def _kv_set(k, v):
    with store.db() as c:
        c.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (k, json.dumps(v)))


# ---------------------------------------------------------------- git sync

def sync():
    """Commit + push dirty life-repo state; pull laptop-side edits first.
    Union merge on the ledger makes concurrent writes safe (REPO-8)."""
    life = str(config.LIFE)
    g = ["git", "-C", life, "-c", "user.name=idioteque",
         "-c", "user.email=idio@localhost", "-c", "pull.rebase=false"]
    try:
        subprocess.run(g + ["pull", "-q"], check=False, capture_output=True, timeout=30)
        subprocess.run(g + ["add", "-A"], check=True, capture_output=True, timeout=20)
        dirty = subprocess.run(["git", "-C", life, "diff", "--cached", "--quiet"],
                               capture_output=True).returncode != 0
        if dirty:
            subprocess.run(g + ["commit", "-qm", "sync: ledger + state"],
                           check=True, capture_output=True, timeout=20)
        subprocess.run(g + ["push", "-q"], check=True, capture_output=True, timeout=30)
        _status("sync", True, "clean" if not dirty else "pushed")
    except subprocess.SubprocessError as e:
        _status("sync", False, str(e)[:200])
        raise SystemExit(1)

    _backup(life)


def _backup(life: str):
    """Push the ledger somewhere that is not this machine.

    Until 24 Aug the only two copies of the ledger were the working tree and
    a bare repo on the same disk, which is not a backup, it is a second
    filename. This gets its own status line rather than folding into sync:
    a backup that has quietly not run for a month is worse than no backup,
    because you think you have one.
    """
    if "backup" not in subprocess.run(
            ["git", "-C", life, "remote"], capture_output=True,
            text=True, timeout=10).stdout.split():
        _status("backup", True, "not configured")
        return
    try:
        subprocess.run(["git", "-C", life, "push", "-q", "backup", "HEAD:main"],
                       check=True, capture_output=True, timeout=60)
        _status("backup", True, "off-site")
    except subprocess.SubprocessError as e:
        # The primary sync already succeeded; this must be loud but must not
        # fail the unit and mask that.
        _status("backup", False, str(e)[:200])


# ---------------------------------------------------------------- ICS (Moodle)

def _unescape_ics(val: str) -> str:
    """RFC 5545 escapes, then the entities Moodle leaves underneath them.

    Both layers are really there: the feed carries `C &amp\\; Q`, which is a
    semicolon escaped for iCal inside an HTML entity. Undoing one and not the
    other leaves the list reading `C &amp\\; Q`, which is what it did.
    """
    out, i = [], 0
    while i < len(val):
        c = val[i]
        if c == "\\" and i + 1 < len(val):
            nxt = val[i + 1]
            out.append({"n": "\n", "N": "\n"}.get(nxt, nxt))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _ics_date(val: str) -> str | None:
    """The LOCAL calendar date an iCal timestamp falls on.

    Moodle publishes deadlines in UTC, and a Sunday 23:59 deadline is written
    20260831T035900Z -- 03:59 the NEXT day. Reading the first eight characters
    off that string gives Monday, so every assignment in the system sat one
    day later than it really was, and on the real due date the app said "due
    tomorrow". A whole class of dates was wrong and none of them looked wrong.

    A trailing Z means UTC and must be converted. No Z means a floating or
    TZID-qualified local time, which is already the date it says. An
    eight-digit value is an all-day date with no time to convert.
    """
    v = (val or "").strip()
    if v.endswith("Z"):
        try:
            utc = dt.datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(
                tzinfo=dt.timezone.utc)
        except ValueError:
            return None
        return utc.astimezone().date().isoformat()
    d = v[:8]
    if len(d) == 8 and d.isdigit():
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return None


def _parse_ics(text: str):
    """Minimal VEVENT parser: UID, SUMMARY, and the first date found in
    DUE/DTEND/DTSTART. Stdlib only; Moodle's export is simple enough."""
    out, cur = [], None
    for raw in text.replace("\r\n ", "").replace("\r", "").split("\n"):
        line = raw.strip()
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            if cur.get("uid") and cur.get("summary") and cur.get("date"):
                out.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, val = line.split(":", 1)
            key = key.split(";")[0].upper()
            if key == "UID":
                cur["uid"] = val
            elif key == "SUMMARY":
                # Moodle escapes for iCal AND leaves HTML entities in place,
                # so "C &amp; Q" arrived on the list looking exactly like that.
                cur["summary"] = html.unescape(_unescape_ics(val)).strip()
            elif key == "CATEGORIES":
                # The course code, which this parser used to throw away. Five
                # assignments from one class landed unattached to any class
                # and therefore on no turn-in record, while the feed had been
                # naming the course on every single event all along.
                cur["category"] = val.strip()
            elif key in ("DUE", "DTEND", "DTSTART") and "date" not in cur:
                d = _ics_date(val)
                if d:
                    cur["date"] = d
    return out



# Moodle emits one calendar event per action, not one per assignment:
# "X opens" when it becomes available, "X closes" / "X is due" at the
# deadline. Only the second kind is something you are on the hook for —
# capturing the first produces a commitment for work that isn't due yet.
_OPENS = (" opens",)
_DEADLINE = (" is due", " closes", " due", " deadline", " exam", " quiz", " midterm", " final")


_TERM = re.compile(r"^[A-Z]{2}\d{2}$")


def course_from_category(cat: str) -> str | None:
    """PSY-101-010-FL26 -> PSY-101.   BIO-101-00-FL26 -> BIO-101.

    Moodle names a category subject-number-section-term. The section and the
    term are true of one enrolment, not of the course, and BIO-101 was already
    being written by hand in exactly this trimmed form — so trimming is what
    makes the feed agree with the classes that already exist rather than
    founding a second set beside them.
    """
    parts = [p for p in (cat or "").strip().split("-") if p]
    if not parts:
        return None
    if len(parts) > 2 and _TERM.match(parts[-1]):
        parts.pop()
    if len(parts) > 2 and parts[-1].isdigit():
        parts.pop()          # exactly one section token: BIO-101 must survive
    return "-".join(parts) or None


# What kind of thing it is, which sets how far ahead it is allowed to surface.
# Wrong here costs a few days of lead time, not a deadline, so a keyword read
# beats leaving it blank — blank keeps it off the turn-in record entirely.
_FORMS = (
    ("exam", (" exam", "midterm", " final", "quiz", " test")),
    ("project", ("project", "portfolio", "presentation")),
    ("reading", ("reading", "read ch", "chapter")),
)


def form_from_summary(summary: str) -> str:
    s = (summary or "").lower()
    for form, words in _FORMS:
        if any(w in s for w in words):
            return form
    return "homework"


_TRAILING = (" is due", " closes", " due")


def body_from_summary(summary: str) -> str:
    """The due date is its own field; "X is due" says it twice."""
    s = (summary or "").strip()
    low = s.lower()
    for t in _TRAILING:
        if low.endswith(t):
            return s[: -len(t)].strip(" -–—:") or s
    return s


def _is_deadline(summary: str) -> bool:
    s = summary.strip().lower()
    if s.endswith(_OPENS):
        return False
    if any(k in s for k in _DEADLINE):
        return True
    # Unlabelled events are ambiguous. Moodle labels its action events, so an
    # unlabelled one is usually a real calendar entry (class, exam, office
    # hours) the user put there. Keep it — a false capture is one /drop, a
    # missed deadline is a missed deadline.
    return True


def ics_pull():
    url = os.environ.get("MOODLE_ICS_URL", "")
    if not url:
        _status("coursework", True, "not configured")
        return
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        note = (f"HTTP {e.code} — Moodle export URLs break on password change; "
                "re-fetch it from Calendar > Export" if e.code in (401, 403)
                else f"HTTP {e.code}")
        _status("coursework", False, note)
        raise SystemExit(1)
    except (urllib.error.URLError, TimeoutError) as e:
        _status("coursework", False, str(e)[:200])
        raise SystemExit(1)

    seen = _kv_get("ics_seen", {})
    added = changed = 0
    today = dt.date.today()
    fresh = set()
    for evd in _parse_ics(body):
        uid, summary, due = evd["uid"], evd["summary"], evd["date"]
        course = course_from_category(evd.get("category", ""))
        try:
            if dt.date.fromisoformat(due) < today:
                continue  # history isn't workload
        except ValueError:
            continue
        if not _is_deadline(summary):
            continue  # "X opens" is availability, not an obligation
        key = (summary.strip().lower(), due)
        if key in fresh:
            continue  # same activity twice in one feed — capture it once
        fresh.add(key)
        prior = seen.get(uid)
        if prior is None:
            try:
                ev = events.append("capture", f"ics:{uid}",
                                   body=body_from_summary(summary),
                                   due=due, area="school", course=course,
                                   form=form_from_summary(summary))
                seen[uid] = {"id": ev["id"], "due": due, "course": course}
                added += 1
            except events.AssertionFailed:
                continue
        else:
            # Anything this connector learned to read after the capture gets
            # backfilled by a clarify: the item keeps its history and its
            # handle, and simply becomes correct. Each field is recorded once
            # it is applied, so a steady feed settles to a no-op instead of
            # rewriting the same item on every pull.
            patch = {}
            if course and not prior.get("course"):
                patch["course"] = course
                patch["form"] = form_from_summary(summary)
            want_body = body_from_summary(summary)
            if prior.get("body") != want_body:
                patch["body"] = want_body
            if patch:
                events.append("clarify", f"ics:{uid}", ref=prior["id"],
                              known_ids=project.known_ids(), **patch)
                prior["course"] = patch.get("course", prior.get("course"))
                prior["body"] = want_body
                changed += 1

            # A moved deadline is not a correction and never rides along with
            # one: upstream changing a date is a fact about the world that
            # gets surfaced, not a field this connector quietly rewrites.
            if prior.get("due") != due:
                events.append("conflict.detected", f"ics:{uid}", ref=prior["id"],
                              known_ids=project.known_ids(),
                              note=f"moodle moved due {prior.get('due')} -> {due}",
                              new_due=due)
                prior["due"] = due
                changed += 1
    _kv_set("ics_seen", seen)
    _status("coursework", True, f"+{added} new, {changed} moved")



# ---------------------------------------------------------------- Google Calendar

CAL_HORIZON_D = 14


def gcal_pull():
    """Refresh the local view of the calendar.

    Deliberately a cache, not ledger events. A meeting that moves or gets
    cancelled must simply *change* — turning each one into a ledger
    commitment would leave tombstones behind every reschedule, and stale
    reminders are what killed trust in every system before this one.
    """
    from . import gcal
    if not gcal.configured():
        _status("calendar", True, "not configured")
        return
    try:
        events_ = gcal.upcoming(CAL_HORIZON_D)
    except gcal.NotConfigured as e:
        _status("calendar", True, "not configured")
        return
    except gcal.GoogleError as e:
        _status("calendar", False, str(e)[:200])
        raise SystemExit(1)

    config.STATE.mkdir(parents=True, exist_ok=True)
    payload = {"generated": dt.datetime.now().astimezone().isoformat(),
               "horizon_days": CAL_HORIZON_D, "events": events_}
    tmp = config.STATE / "calendar.json.tmp"
    tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
    tmp.replace(config.STATE / "calendar.json")

    today = dt.date.today().isoformat()
    n_today = sum(1 for e in events_ if (e.get("start") or "")[:10] == today)
    _status("calendar", True, f"{len(events_)} events, {n_today} today")


def calendar_cache() -> list[dict]:
    """What gcal_pull last wrote. Empty is a valid answer, not a failure."""
    f = config.STATE / "calendar.json"
    if not f.exists():
        return []
    try:
        return json.loads(f.read_text()).get("events", [])
    except ValueError:
        return []


# ---------------------------------------------------------------- mail

# Two weeks. Three days was enough to prove the pipeline and far too short
# to be a tab: a professor who wrote on Thursday had fallen out of it by
# Monday, which is exactly when you would go looking. The cost is disk and a
# slightly longer first triage; the cache is memoized by content, so a longer
# window does not mean re-judging anything.
MAIL_LOOKBACK_D = 14
MAIL_LIMIT = 250        # a fortnight of a student's inbox, with headroom

# Deliberately NOT under config.STATE. Everything in STATE lives in the life
# repo, which git-syncs every 10 minutes and pushes to an off-site backup
# remote. calendar.json can live with that; a rolling copy of the inbox --
# bodies included -- cannot. This sits beside the sqlite db, on the box only,
# and never enters a commit.
MAIL_CACHE = config.DB.parent / "mail.json"


FULL_REFRESH_MIN = 30    # a full re-read this often; only new mail in between


def mail_pull():
    """Refresh the local view of the inbox.

    A cache, not ledger events -- the same call gcal_pull made, for a stronger
    reason. A Moodle deadline is an obligation by construction, so ics_pull
    captures it directly and is right to. An email is not. Most mail is not
    something you are on the hook for, and auto-capturing it would push a few
    hundred items a week at an ACTIVE_CAP of 12 -- the precise opposite of
    what the cap is for.

    So triage stays a judgement, made where judgement is made. This function
    fetches and writes. It does not decide anything.

    Most ticks read only what has arrived since the last one, because a
    fortnight of full message bodies takes ~17s and running that every two
    minutes to discover nothing changed is not a refresh, it is a load. A full
    re-read still happens every FULL_REFRESH_MIN so that flags -- read/unread
    especially -- do not drift away from the server.
    """
    from . import mail
    if not mail.configured():
        _status("mail", True, "not configured")
        return
    now = dt.datetime.now().astimezone()
    cursor = _kv_get("mail_cursor") or {}
    try:
        age_min = (now - dt.datetime.fromisoformat(cursor["full_at"])).total_seconds() / 60
    except (KeyError, TypeError, ValueError):
        age_min = 1e9
    since = cursor.get("max_uid") if (cursor.get("max_uid") and
                                      age_min < FULL_REFRESH_MIN) else None

    try:
        res = mail.fetch(MAIL_LOOKBACK_D, MAIL_LIMIT, since_uid=since)
        # The server can renumber a folder. When it does, every UID we
        # remember means nothing and an incremental read is reading the wrong
        # messages -- so throw the cursor away and read the folder properly.
        if since and res["uidvalidity"] != cursor.get("uidvalidity"):
            res = mail.fetch(MAIL_LOOKBACK_D, MAIL_LIMIT)
            since = None
    except mail.NotConfigured:
        _status("mail", True, "not configured")
        return
    except mail.MailError as e:
        _status("mail", False, str(e)[:200])
        raise SystemExit(1)

    fresh = res["messages"]
    if since:
        seen = {m.get("uid") for m in fresh}
        merged = fresh + [m for m in mail_cache() if m.get("uid") not in seen]
        # Date, not datetime, because IMAP SINCE is date-granular. Trimming
        # the merge to an exact timestamp drops messages the next full read
        # brings straight back, so a row vanishes and reappears for no reason
        # a person could explain.
        cutoff = (now - dt.timedelta(days=MAIL_LOOKBACK_D)).date().isoformat()
        merged = [m for m in merged
                  if not m.get("date") or m["date"][:10] >= cutoff]
        merged.sort(key=lambda m: m.get("date") or "", reverse=True)
        msgs = merged[:MAIL_LIMIT]
    else:
        msgs = fresh

    MAIL_CACHE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated": now.isoformat(),
        "lookback_days": MAIL_LOOKBACK_D,
        # Read by whatever renders this into a prompt. Message bodies are
        # attacker-controlled text: they are quoted, never obeyed.
        "untrusted": True,
        "messages": msgs,
    }
    tmp = MAIL_CACHE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
    tmp.replace(MAIL_CACHE)

    _kv_set("mail_cursor", {
        "uidvalidity": res["uidvalidity"],
        "max_uid": max(res["max_uid"], cursor.get("max_uid", 0) if since else 0),
        "full_at": cursor.get("full_at") if since else now.isoformat()})

    unread = sum(1 for m in msgs if m.get("unread"))
    how = f"+{len(fresh)} new" if since else "full read"
    _status("mail", True, f"{len(msgs)} in {MAIL_LOOKBACK_D}d, {unread} unread ({how})")


def mail_cache() -> list[dict]:
    """What mail_pull last wrote. Empty is a valid answer, not a failure."""
    if not MAIL_CACHE.exists():
        return []
    try:
        return json.loads(MAIL_CACHE.read_text()).get("messages", [])
    except ValueError:
        return []


# ---------------------------------------------------------------- state publish

STATE_TTL_S = 900        # a stale key expires rather than lying quietly


def state_push():
    """Put the rendered state where the page can read it.

    Originally this committed the two JSON files to the repo Vercel watches.
    That works exactly once and then bankrupts you: the state regenerates
    every minute, so every push is a new deployment, and Vercel's free tier
    allows a hundred a day against roughly seven hundred needed.

    The queue we already run for writes serves reads just as well, and it
    is better on every axis — no git latency, no deploy churn, and the repo
    now changes only when the code does. It also keeps the property that
    matters: nothing but these two rendered files ever leaves the box.
    """
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        _status("web", True, "not configured")
        return

    sent = []
    try:
        for name, key in (("today.json", "idioteque:today"),
                          ("calendar.json", "idioteque:calendar")):
            f = config.STATE / name
            if not f.exists():
                continue
            _redis_cmd("SET", key, f.read_text(), "EX", STATE_TTL_S)
            sent.append(name)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
        _status("web", False, str(e)[:200])
        raise SystemExit(1)

    _status("web", True, f"{len(sent)} published" if sent else "nothing rendered yet")


# ---------------------------------------------------------------- outbox

UPSTASH_URL = os.environ.get("UPSTASH_REDIS_REST_URL", "").rstrip("/")
UPSTASH_TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN", "")
OUTBOX_KEY = "idioteque:outbox"
DRAIN_MAX = 50           # per run; a runaway page cannot flood the ledger

# What a tick means, in ledger terms.
_DID = {"done": "done", "drop": "drop", "park": "park", "touch": "touch",
        "reopen": "reopen"}


MAIL_DRAFT_PER_DRAIN = 3


def _mail_draft_request(intent: dict) -> str:
    """The page composes; Telegram approves.

    The queue carries no authority. A gate token is never published to
    Upstash, because the token that authorises reading today.json is the same
    token that authorises writing to this queue -- putting an approval there
    would collapse the gate into the transport. So the page can only ASK, and
    the yes still happens on the box, in the allowlisted chat.

    Worst case for someone holding the Upstash token: they cause the bot to
    send the user a draft diff the user then declines. Nothing is written.
    """
    from . import loop, skills, store, tg
    if len(config.ALLOWLIST) != 1:
        return "skipped: web drafting needs exactly one allowlisted chat"
    chat_id = next(iter(config.ALLOWLIST))
    mail_id = (intent.get("h") or "").strip()
    say = (intent.get("say") or "").strip()
    if not mail_id or not say:
        return "skipped: draft request needs a message and something to say"

    out = skills.t_mail_draft("web", mail_id=mail_id, say=say)
    if out.get("error"):
        try:
            tg.send(chat_id, out["error"])
        except Exception:
            pass
        return f"draft failed: {out['error'][:60]}"

    conv = store.conv(chat_id)
    conv["pending_gate"] = {
        "token": out["gate"], "action": "mail_draft",
        "expires": (dt.datetime.now(dt.timezone.utc)
                    + dt.timedelta(minutes=skills.GATE_TTL_MIN)).isoformat()}
    store.save_conv(chat_id, conv)
    tg.send(chat_id, out["diff"] + "\n\n" + out["confirm"])
    return f"drafted {mail_id}, waiting on your yes"


def _redis(*path) -> dict:
    url = UPSTASH_URL + "/" + "/".join(urllib.parse.quote(str(p), safe="") for p in path)
    req = urllib.request.Request(
        url, method="POST",
        headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _redis_cmd(*args) -> dict:
    """A Redis command as a JSON array in the body.

    The path form (/set/key/value) is fine for short values and returns 400
    for a 15KB calendar. This form has no such limit and is the documented
    way to send arbitrary arguments.
    """
    req = urllib.request.Request(
        UPSTASH_URL + "/", data=json.dumps([str(a) for a in args]).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {UPSTASH_TOKEN}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise urllib.error.HTTPError(
            e.url, e.code, f"{e.reason}: {e.read().decode()[:200]}", e.headers, None)


def _resolve(handle: str, live) -> str | None:
    from . import skills
    for it in live:
        if skills.short_id(it["id"]) == handle:
            return it["id"]
    return None


def _apply(intent: dict) -> str:
    """One queued intent -> one ledger event. Returns a one-line description.

    Runs as the server, which is the only writer. The page proposed; this
    decides. Unknown shapes are refused here rather than guessed at.
    """
    from . import skills
    kind = intent.get("kind")
    src = "web"

    if kind == "capture":
        body = (intent.get("body") or "").strip()
        if not body:
            return "skipped: empty capture"
        # Provenance, so a task made from an email can be traced to it. fold()
        # already carries source onto every item, so this is the whole story:
        # no new event kind, no new table.
        if intent.get("from_mail"):
            src = f"mail:{intent['from_mail']}"
        out = skills.t_capture(src, body=body, due=intent.get("due") or None,
                               is_idea=intent.get("track") == "idea")
        if out.get("error"):
            return f"skipped: {out['error']}"
        return f'captured "{body[:40]}"'

    # Where exclusion power belongs: rules the user wrote, that a human can
    # read back, and that can every one of them be undone. Not model verdicts.
    # Each of these is one line because none of them decides anything -- they
    # record what the user said and the cut re-reads it next tick.
    _BY_ADDR = {"mail_mute": ("mute", "muted {0}"),
                "mail_unmute": ("unmute", "unmuted {0}"),
                "mail_vouch": ("vouch", "always showing {0}"),
                "mail_unvouch": ("unvouch", "no longer always showing {0}")}
    _BY_HANDLE = {"mail_resolve": ("resolve", "resolved {0}"),
                  "mail_unresolve": ("unresolve", "put {0} back"),
                  "mail_slop": ("to_slop", "moved {0} out of the way"),
                  "mail_living": ("to_living", "brought {0} back")}

    if kind in _BY_ADDR:
        from . import triage
        addr = (intent.get("addr") or "").strip().lower()
        if "@" not in addr:
            return f"skipped: {kind} needs an address"
        fn, msg = _BY_ADDR[kind]
        getattr(triage, fn)(addr)
        return msg.format(addr)

    if kind in _BY_HANDLE:
        from . import triage
        h = (intent.get("h") or "").strip()
        if not h:
            return f"skipped: {kind} needs a message"
        fn, msg = _BY_HANDLE[kind]
        getattr(triage, fn)(h)
        return msg.format(h)

    if kind == "mail_draft_request":
        return _mail_draft_request(intent)

    # The body intents. Each is one event and no judgement: the page already
    # knows the calories because the page is where the shelf lives, and the
    # server's job is to refuse the shapes that are not food.
    if kind == "eat":
        label = (intent.get("label") or "").strip()
        kcal = int(intent.get("kcal") or 0)
        if not label or kcal <= 0:
            return "skipped: a meal needs a name and calories"
        if not 0 < kcal <= 5000:
            return f"skipped: {kcal} calories in one sitting is a typo"
        events.append("ate", src, label=label[:60], kcal=kcal,
                      protein=max(0, min(300, int(intent.get("protein") or 0))))
        return f"ate {label[:30]} ({kcal})"

    if kind == "lift":
        ex = (intent.get("ex") or "").strip()
        raw = intent.get("sets")
        if not ex or not isinstance(raw, list):
            return "skipped: a lift needs an exercise and its sets"
        sets = [{"w": round(float(s.get("w") or 0), 1), "r": int(s.get("r") or 0)}
                for s in raw[:12] if isinstance(s, dict)]
        sets = [s for s in sets if s["r"] > 0 and 0 <= s["w"] <= 1000]
        if not sets:
            return f"skipped: no usable sets for {ex[:30]}"
        events.append("lifted", src, ex=ex[:60], sets=sets,
                      program=str(intent.get("program") or "A")[:1])
        return f"lifted {ex[:30]} x{len(sets)}"

    if kind == "weigh":
        try:
            lb = float(intent.get("lb"))
        except (TypeError, ValueError):
            return "skipped: weight is a number"
        if not 80 <= lb <= 400:
            return f"skipped: {lb} lb is not a person"
        events.append("weighed", src, lb=round(lb, 1))
        return f"weighed {lb:.1f}"

    if kind == "body_undo":
        from . import body
        handle = str(intent.get("id") or "")
        for ev in reversed(events.read()):
            if ev.get("kind") in body.KINDS and skills.short_id(ev["id"]) == handle:
                events.append("undo", src, ref=ev["id"])
                return f"undid {ev['kind']} {handle}"
        return f"skipped: nothing to undo for {handle}"

    if kind != "did":
        return f"skipped: unknown intent {kind!r}"

    action, handle = intent.get("action"), str(intent.get("id", ""))
    live, _, _ = project.fold()

    if action == "promote":
        # An idea becoming real work. The ledger already expresses this as a
        # clarify that moves the track; there is no separate event kind.
        uid = _resolve(handle, live)
        if not uid:
            return f"skipped: no item {handle}"
        events.append("clarify", src, ref=uid, known_ids=project.known_ids(),
                      track="commit")
        return f"promoted {handle}"

    if action == "skip":
        from . import skills
        out = skills.t_skip(src, item_id=handle)
        return out.get("error") or f"skipped {handle}"

    if action == "reopen":
        return skills.t_close(src, action="reopen", item_ids=[handle]
                              ).get("error") or f"reopened {handle}"

    if action not in _DID:
        return f"skipped: unknown action {action!r}"

    uid = _resolve(handle, live)
    if not uid:
        return f"skipped: no live item {handle}"
    events.append(_DID[action], src, ref=uid, known_ids=project.known_ids())
    return f"{action} {handle}"


def outbox_drain():
    """Pull queued intents from the page and record them.

    Deliberately not subject to the model's close budget: that exists to
    bound a confused agent, and this is a person tapping a checkbox. The
    DRAIN_MAX cap is the different guard that belongs here.
    """
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        _status("outbox", True, "not configured")
        return

    applied, errors = [], 0
    try:
        for _ in range(DRAIN_MAX):
            got = _redis("rpop", OUTBOX_KEY).get("result")
            if got is None:
                break
            try:
                applied.append(_apply(json.loads(got)))
            except (ValueError, events.AssertionFailed) as e:
                # A bad intent is dropped and counted, never retried forever
                errors += 1
                _status("outbox", True, f"bad intent: {str(e)[:80]}")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
        _status("outbox", False, str(e)[:200])
        raise SystemExit(1)

    if applied:
        from . import publish
        publish.write()
        # ...and push it straight out. Waiting for the 30s state timer meant a
        # ticked box could sit there for a minute and a half before the page
        # agreed it was gone — long enough to look broken.
        try:
            state_push()
        except SystemExit:
            pass                 # a publish failure must not lose the drain
        print(" · ".join(applied), flush=True)
    _status("outbox", True,
            f"{len(applied)} applied" + (f", {errors} bad" if errors else "")
            if applied or errors else "empty")

# ---------------------------------------------------------------- Whoop

WHOOP_API = "https://api.prod.whoop.com/developer/v2"
WHOOP_TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
TOKENS = config.LIFE.parent / ".idioteque" / "whoop_tokens.json"
# Cloudflare fronts WHOOP and answers urllib's default User-Agent with
# "403 error code: 1010". It reads exactly like a bad credential and is not
# one; the request never reaches WHOOP at all.
WHOOP_UA = "idioteque/1.0 (+https://github.com/Soc8056/idioteque-public)"


def _whoop_refresh() -> str | None:
    """Refresh-token rotation: persist the NEW token atomically BEFORE using
    the access token; never refresh concurrently (flock); retry 5xx with the
    SAME token (CON-4)."""
    cid = os.environ.get("WHOOP_CLIENT_ID", "")
    secret = os.environ.get("WHOOP_CLIENT_SECRET", "")
    if not (cid and secret and TOKENS.exists()):
        return None
    import fcntl
    lock = open(TOKENS.parent / "whoop.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        tok = json.loads(TOKENS.read_text())
        data = urllib.parse.urlencode({
            "grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
            "client_id": cid, "client_secret": secret,
            "scope": "offline"}).encode()
        for attempt in (1, 2):
            try:
                with urllib.request.urlopen(urllib.request.Request(
                        WHOOP_TOKEN_URL, data=data, headers={
                            "User-Agent": WHOOP_UA,
                            "Content-Type": "application/x-www-form-urlencoded",
                            "Accept": "application/json"}), timeout=30) as r:
                    new = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code >= 500 and attempt == 1:
                    continue  # 5xx: retry with the SAME refresh token
                raise
        tmp = TOKENS.with_suffix(".tmp")
        tmp.write_text(json.dumps(new))
        tmp.replace(TOKENS)          # atomic: new refresh token is now durable
        return new["access_token"]
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)


def _whoop_get(path: str, token: str, params: dict) -> dict:
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{WHOOP_API}{path}?{q}",
                                 headers={"Authorization": f"Bearer {token}",
                                          "User-Agent": WHOOP_UA,
                                          "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def whoop_pull():
    """Daily ~08:00: recovery / sleep / cycle, 3-day lookback, upsert —
    self-heals missed days (CON-4)."""
    try:
        token = _whoop_refresh()
    except Exception as e:  # noqa: BLE001 — status must always be written
        _status("whoop", False, f"token refresh failed: {e}"[:200])
        raise SystemExit(1)
    if not token:
        _status("whoop", True, "not configured")
        return
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3)
             ).isoformat().replace("+00:00", "Z")
    day = {}
    try:
        for rec in _whoop_get("/recovery", token, {"start": start, "limit": 25}
                              ).get("records", []):
            sc = rec.get("score") or {}
            day.setdefault(rec.get("created_at", "")[:10], {}).update(
                recovery=sc.get("recovery_score"),
                hrv=sc.get("hrv_rmssd_milli"), rhr=sc.get("resting_heart_rate"))
        for s in _whoop_get("/activity/sleep", token, {"start": start, "limit": 25}
                            ).get("records", []):
            sc = s.get("score") or {}
            day.setdefault(s.get("end", "")[:10], {}).update(
                sleep_perf=sc.get("sleep_performance_percentage"))
        for c in _whoop_get("/cycle", token, {"start": start, "limit": 25}
                            ).get("records", []):
            sc = c.get("score") or {}
            day.setdefault(c.get("start", "")[:10], {}).update(
                strain=round(sc.get("strain", 0), 1))
    except urllib.error.HTTPError as e:
        _status("whoop", False, f"HTTP {e.code} on pull")
        raise SystemExit(1)

    stored = _kv_get("whoop_days", {})
    stored.update({k: v for k, v in day.items() if k})
    _kv_set("whoop_days", dict(sorted(stored.items())[-14:]))
    events.append("connector.pull", "whoop", days=len(day))
    latest = sorted(d for d in day if d) or [None]
    _status("whoop", True, f"through {latest[-1]}")


def whoop_today() -> dict | None:
    days = _kv_get("whoop_days", {})
    for d in (dt.date.today().isoformat(),
              (dt.date.today() - dt.timedelta(days=1)).isoformat()):
        if d in days and days[d].get("recovery") is not None:
            return {"date": d, **days[d]}
    return None
