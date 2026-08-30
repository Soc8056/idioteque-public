"""Google Calendar. Read everything, write only where Google itself will
let us — stdlib only, no client library.

Two scopes, chosen deliberately:

  calendar.readonly     see every calendar: class times, rooms, who's in
                        the meeting, the call link
  calendar.app.created  create secondary calendars and manage events ON
                        THOSE ONLY

The second one is the point. "Writes never touch your primary calendar"
stops being a promise this code makes and becomes a rule Google enforces:
even a bug here cannot delete your real calendar, because the token is not
authorised to. The dedicated calendar is created by us, so it qualifies.

Published In Production, unverified — Testing mode expires refresh tokens
after 7 days, which would break this every week.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from . import config

API = "https://www.googleapis.com/calendar/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPES = ("https://www.googleapis.com/auth/calendar.readonly "
          "https://www.googleapis.com/auth/calendar.app.created")
CAL_NAME = "Idioteque"
TOKENS = config.DB.parent / "gcal_tokens.json"


class NotConfigured(Exception):
    """No credentials yet. Callers report this; they never crash on it."""


class GoogleError(Exception):
    pass


# ---------------------------------------------------------------- auth

def _client() -> tuple[str, str]:
    cid = os.environ.get("GOOGLE_CLIENT_ID", "")
    sec = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    if not cid or not sec:
        raise NotConfigured("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set")
    return cid, sec


def _post_form(url: str, fields: dict) -> dict:
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type":
                                          "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise GoogleError(f"{e.code}: {e.read().decode()[:300]}") from e


def _save_tokens(tok: dict):
    """Atomic, and written before the access token is ever used — a crash
    mid-refresh must not lose the refresh token (the whoop lesson)."""
    TOKENS.parent.mkdir(parents=True, exist_ok=True)
    tmp = TOKENS.with_suffix(".tmp")
    tmp.write_text(json.dumps(tok))
    os.chmod(tmp, 0o600)
    tmp.replace(TOKENS)


def _load_tokens() -> dict:
    if not TOKENS.exists():
        raise NotConfigured("no Google tokens yet — run tools/gcal_authorize.py")
    return json.loads(TOKENS.read_text())


def access_token() -> str:
    tok = _load_tokens()
    exp = tok.get("expires_at", 0)
    now = dt.datetime.now(dt.timezone.utc).timestamp()
    if tok.get("access_token") and exp - now > 120:
        return tok["access_token"]

    cid, sec = _client()
    fresh = _post_form(TOKEN_URL, {
        "client_id": cid, "client_secret": sec,
        "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
    tok["access_token"] = fresh["access_token"]
    tok["expires_at"] = now + fresh.get("expires_in", 3600)
    # Google usually omits refresh_token on refresh; keep the one we have.
    if fresh.get("refresh_token"):
        tok["refresh_token"] = fresh["refresh_token"]
    _save_tokens(tok)
    return tok["access_token"]


def configured() -> bool:
    try:
        _client()
        return TOKENS.exists()
    except NotConfigured:
        return False


# ---------------------------------------------------------------- transport

def _api(method: str, path: str, params: dict | None = None,
         body: dict | None = None) -> dict:
    url = f"{API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {access_token()}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:400]
        if e.code in (401, 403):
            raise GoogleError(
                f"{e.code} — token rejected. If you re-consented or changed "
                f"scopes, re-run tools/gcal_authorize.py. {detail}") from e
        raise GoogleError(f"{e.code}: {detail}") from e


def _paged(path: str, params: dict, key: str = "items") -> list[dict]:
    out, page = [], None
    for _ in range(20):                       # hard stop; never loop forever
        p = dict(params)
        if page:
            p["pageToken"] = page
        resp = _api("GET", path, params=p)
        out.extend(resp.get(key, []))
        page = resp.get("nextPageToken")
        if not page:
            break
    return out


# ---------------------------------------------------------------- read

def calendars() -> list[dict]:
    return _paged("/users/me/calendarList", {"maxResults": 250})


def _conference(ev: dict) -> str | None:
    if ev.get("hangoutLink"):
        return ev["hangoutLink"]
    for ep in (ev.get("conferenceData") or {}).get("entryPoints") or []:
        if ep.get("entryPointType") == "video" and ep.get("uri"):
            return ep["uri"]
    return None


def upcoming(days: int = 14) -> list[dict]:
    """Every event on every calendar, normalised and sorted.

    singleEvents expands recurrence, so "every Sunday" arrives as real
    dated occurrences rather than a rule we would have to evaluate.
    """
    now = dt.datetime.now().astimezone()
    tmin = now.isoformat()
    tmax = (now + dt.timedelta(days=days)).isoformat()
    out = []
    for cal in calendars():
        if cal.get("selected") is False:
            continue
        items = _paged(f"/calendars/{urllib.parse.quote(cal['id'])}/events", {
            "timeMin": tmin, "timeMax": tmax, "singleEvents": "true",
            "orderBy": "startTime", "maxResults": 250})
        for ev in items:
            if ev.get("status") == "cancelled":
                continue
            # A meeting you turned down is not somewhere you need to be. It
            # still sits on the calendar, so without this it would rank, and
            # you would get a text 30 minutes before something you declined.
            if any(a.get("self") and a.get("responseStatus") == "declined"
                   for a in ev.get("attendees") or []):
                continue
            start, end = ev.get("start", {}), ev.get("end", {})
            all_day = "date" in start
            who = [a.get("displayName") or a.get("email")
                   for a in ev.get("attendees") or []
                   if not a.get("self") and not a.get("resource")]
            out.append({
                "id": ev["id"],
                "calendar": cal.get("summary", ""),
                "calendar_id": cal["id"],
                "title": ev.get("summary", "(no title)"),
                "start": start.get("dateTime") or start.get("date"),
                "end": end.get("dateTime") or end.get("date"),
                "all_day": all_day,
                "location": ev.get("location"),
                "link": _conference(ev),
                "who": [w for w in who if w][:8],
                "url": ev.get("htmlLink"),
                "mine": cal.get("primary", False),
            })
    out.sort(key=lambda e: (e["start"] or ""))
    return out


# ---------------------------------------------------------------- write

def ensure_calendar() -> str:
    """The dedicated calendar, created if missing. Its id is cached — with
    calendar.app.created this is the only calendar we can write to at all."""
    tok = _load_tokens()
    if tok.get("calendar_id"):
        return tok["calendar_id"]
    for cal in calendars():
        if cal.get("summary") == CAL_NAME:
            tok["calendar_id"] = cal["id"]
            _save_tokens(tok)
            return cal["id"]
    made = _api("POST", "/calendars", body={
        "summary": CAL_NAME,
        "description": "Written by Idioteque. Edit an event here and it is "
                       "yours — Idioteque will never touch it again.",
        "timeZone": config.TZ})
    tok["calendar_id"] = made["id"]
    _save_tokens(tok)
    return made["id"]


def _cal_path(suffix: str = "") -> str:
    return f"/calendars/{urllib.parse.quote(ensure_calendar())}/events{suffix}"


def managed() -> list[dict]:
    """Events on our calendar, with the marks that decide what we may touch."""
    now = dt.datetime.now().astimezone()
    items = _paged(_cal_path(), {
        "timeMin": (now - dt.timedelta(days=1)).isoformat(),
        "timeMax": (now + dt.timedelta(days=400)).isoformat(),
        "singleEvents": "false", "maxResults": 250})
    out = []
    for ev in items:
        props = (ev.get("extendedProperties") or {}).get("private") or {}
        out.append({
            "id": ev["id"], "title": ev.get("summary", ""),
            "start": (ev.get("start") or {}).get("dateTime")
                     or (ev.get("start") or {}).get("date"),
            "recurrence": ev.get("recurrence"),
            "key": props.get("idioteque_key"),
            "stamp": props.get("idioteque_stamp"),
            "status": ev.get("status"),
            # Google bumps the sequence when a human edits the event — but
            # "delete this and all following" rewrites the RRULE with an UNTIL
            # and does not always bump it. Compare the rule we wrote too, or a
            # truncation we caused reads as untouched and gets overwritten.
            "human_edited": (
                str(ev.get("sequence", 0)) != props.get("idioteque_seq", "0")
                or (props.get("idioteque_rrule") is not None
                    and props.get("idioteque_rrule") != json.dumps(ev.get("recurrence")))),
        })
    return out


def insert(title: str, start: dt.datetime, end: dt.datetime,
           key: str, rrule: str | None = None,
           location: str | None = None, description: str | None = None) -> dict:
    body = {
        "summary": title,
        "start": {"dateTime": start.isoformat(), "timeZone": config.TZ},
        "end": {"dateTime": end.isoformat(), "timeZone": config.TZ},
        "extendedProperties": {"private": {
            "idioteque_key": key,
            "idioteque_stamp": dt.datetime.now().astimezone().isoformat(),
            "idioteque_seq": "0"}},
    }
    if rrule:
        body["recurrence"] = [rrule if rrule.startswith("RRULE:") else f"RRULE:{rrule}"]
    if location:
        body["location"] = location
    if description:
        body["description"] = description
    made = _api("POST", _cal_path(), body=body)
    # record the sequence Google assigned, so a later human edit is detectable
    seq = str(made.get("sequence", 0))
    _api("PATCH", _cal_path(f"/{made['id']}"), body={
        "extendedProperties": {"private": {
            "idioteque_key": key,
            "idioteque_stamp": body["extendedProperties"]["private"]["idioteque_stamp"],
            "idioteque_rrule": json.dumps(made.get("recurrence")),
            "idioteque_seq": seq}}})
    return made


def cancel(event_id: str):
    """Terminal. A cancelled event is never recreated (the tombstone rule)."""
    _api("DELETE", _cal_path(f"/{event_id}"))
