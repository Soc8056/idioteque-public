"""What the web interface reads.

state/today.json is the contract between the agent and the page. The page is
static: no database, no server, no logic of its own beyond rendering this.
Everything the page needs to show — and every handle it needs to send a
check-off back with — is in here.

Regenerated on every message and once a minute, so it is never more than a
minute behind the ledger.
"""

from __future__ import annotations

import datetime as dt
import json
import urllib.parse

from . import body, config, connectors, project, rank, skills

# Colours are assigned per class in file order, so they stay put as classes
# are added. Chosen to hold up in both modes and to survive the common forms
# of colour blindness — they differ in lightness, not only in hue.
PALETTE = ["#0f62fe", "#9a6200", "#0a7d33", "#6f42c1", "#b3261e", "#0f7f8f"]

DAY_ENDS = 22          # gaps aren't computed past this hour
MIN_GAP_MIN = 15       # shorter than this isn't a window, it's a walk


def _item(it, score=None, why=None) -> dict:
    age = (dt.datetime.now().astimezone() - it["touched"]).days
    return {"id": skills.short_id(it["id"]), "body": it["body"],
            "due": it.get("due"), "target": rank.work_by(it),
            "who": it.get("who"),
            "size": it.get("size"), "area": it.get("area"),
            "age_days": age,
            "score": round(score, 1) if score is not None else None,
            "why": why or []}


def gaps(events_, now=None) -> list[dict]:
    """Free stretches between now and the end of the day.

    The calendar says when you are busy; the ledger says what you owe.
    Neither alone can answer "I've got 40 minutes" — this is the crossing,
    and it is the difference between a list and a plan.
    """
    now = now or dt.datetime.now().astimezone()
    end = now.replace(hour=DAY_ENDS, minute=0, second=0, microsecond=0)
    if now >= end:
        return []

    busy = []
    for e in events_:
        if e.get("all_day") or not e.get("start") or not e.get("end"):
            continue
        try:
            s = dt.datetime.fromisoformat(e["start"])
            f = dt.datetime.fromisoformat(e["end"])
        except ValueError:
            continue
        if s.tzinfo is None:
            s = s.replace(tzinfo=now.tzinfo)
        if f.tzinfo is None:
            f = f.replace(tzinfo=now.tzinfo)
        if f <= now or s >= end:
            continue
        busy.append((max(s, now), min(f, end), e.get("title", "")))
    busy.sort()

    # merge overlaps, or two back-to-back classes read as two tiny gaps
    merged = []
    for s, f, title in busy:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], f), merged[-1][2])
        else:
            merged.append((s, f, title))

    out, cursor = [], now
    for s, f, title in merged:
        if (s - cursor).total_seconds() / 60 >= MIN_GAP_MIN:
            out.append({"start": cursor.isoformat(), "end": s.isoformat(),
                        "minutes": int((s - cursor).total_seconds() // 60),
                        "until": title})
        cursor = max(cursor, f)
    if (end - cursor).total_seconds() / 60 >= MIN_GAP_MIN:
        out.append({"start": cursor.isoformat(), "end": end.isoformat(),
                    "minutes": int((end - cursor).total_seconds() // 60),
                    "until": None})
    return out


def free_now(events_, now=None) -> dict:
    """Are you free *right now*, and for how long — or are you in something?

    gaps() answers "when are the windows today", which is a different
    question. Reading the first gap as "you have 25 minutes" while you are
    sitting in a lecture until 14:50 is worse than saying nothing, because
    it is confidently wrong about the only thing being asked.
    """
    now = now or dt.datetime.now().astimezone()
    for e in events_:
        if e.get("all_day") or not e.get("start") or not e.get("end"):
            continue
        try:
            s_, f_ = (dt.datetime.fromisoformat(e["start"]),
                      dt.datetime.fromisoformat(e["end"]))
        except ValueError:
            continue
        if s_.tzinfo is None:
            s_ = s_.replace(tzinfo=now.tzinfo)
        if f_.tzinfo is None:
            f_ = f_.replace(tzinfo=now.tzinfo)
        if s_ <= now < f_:
            return {"free": False, "in": e.get("title", ""),
                    "until": f_.strftime("%H:%M"),
                    "minutes_left": int((f_ - now).total_seconds() // 60)}

    g = gaps(events_, now)
    if not g:
        return {"free": True, "minutes": 0, "until": None,
                "note": "nothing left on the calendar today"}
    first = g[0]
    start = dt.datetime.fromisoformat(first["start"])
    if (start - now).total_seconds() > 120:      # the window isn't open yet
        return {"free": False, "in": None, "next_window_at": start.strftime("%H:%M"),
                "next_window_minutes": first["minutes"]}
    return {"free": True, "minutes": first["minutes"], "until": first["until"]}


# ---------------------------------------------------------------- conflicts

def calendar_window() -> dict:
    """The cache's own account of itself: when it was written and how far it
    can see. Needed because "no events then" and "I cannot see that far" are
    completely different answers and only one of them is safe to act on."""
    f = config.STATE / "calendar.json"
    if not f.exists():
        return {"ok": False, "reason": "the calendar has never been pulled"}
    try:
        payload = json.loads(f.read_text())
    except ValueError:
        return {"ok": False, "reason": "the calendar cache is unreadable"}
    gen = payload.get("generated")
    try:
        generated = dt.datetime.fromisoformat(gen)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "the calendar cache has no timestamp"}
    days = int(payload.get("horizon_days") or 0)
    age_h = (dt.datetime.now().astimezone() - generated).total_seconds() / 3600
    if age_h > CAL_STALE_H:
        return {"ok": False, "reason": f"the calendar hasn't refreshed in "
                                       f"{int(age_h)}h, so I can't trust it"}
    return {"ok": True, "generated": gen, "horizon": (generated + dt.timedelta(days=days)),
            "events": payload.get("events", [])}


CAL_STALE_H = 12       # beyond this the cache is evidence of nothing


def busy_at(start: dt.datetime, end: dt.datetime) -> dict:
    """Is anything already in the calendar between start and end?

    Three outcomes, and the third is the one that matters: FREE, BUSY, or
    UNKNOWN. The cache covers a fixed horizon and only the calendars gcal
    pulls, so a meeting proposed a month out is not free — it is unseen.
    Saying "you're free" about a slot this cannot see is the exact failure
    this function exists to prevent, so unknown is returned loudly and is
    never collapsed into free.
    """
    win = calendar_window()
    if not win["ok"]:
        return {"known": False, "why": win["reason"], "conflicts": []}
    if start.tzinfo is None:
        start = start.astimezone()
    if end.tzinfo is None:
        end = end.astimezone()
    if end > win["horizon"]:
        return {"known": False, "conflicts": [],
                "why": f"that's past {win['horizon'].strftime('%-d %b')}, which is "
                       f"as far as my calendar copy goes"}

    hits = []
    for e in win["events"]:
        if not e.get("start") or not e.get("end"):
            continue
        if e.get("all_day"):
            continue          # an all-day event is not a booked hour
        try:
            s = dt.datetime.fromisoformat(e["start"])
            f = dt.datetime.fromisoformat(e["end"])
        except ValueError:
            continue
        if s.tzinfo is None:
            s = s.replace(tzinfo=start.tzinfo)
        if f.tzinfo is None:
            f = f.replace(tzinfo=start.tzinfo)
        if s < end and start < f:          # half-open overlap
            hits.append({"title": e.get("title", "(untitled)"),
                         "start": s.isoformat(), "end": f.isoformat(),
                         "when": s.strftime("%a %-d %b %-I:%M%p")
                                  .replace("AM", "am").replace("PM", "pm")})
    hits.sort(key=lambda h: h["start"])
    return {"known": True, "conflicts": hits, "free": not hits}


def describe_conflicts(check: dict) -> str:
    """One line for a human. Facts only — it reports what is on the calendar
    and never characterises the choice (LAW: report, don't diagnose)."""
    if not check.get("known"):
        return f"!! can't check that time — {check.get('why', 'no calendar data')}"
    if check.get("free"):
        return "nothing else on your calendar then"
    return "!! clashes with " + "; ".join(
        f"{c['title']} ({c['when']})" for c in check["conflicts"][:3])


DAY_STARTS = 9         # nothing is offered to anyone before this hour


def windows(days: int = 7, min_min: int = 30) -> list[dict]:
    """Free stretches over the next `days`, for offering to someone else.

    gaps() answers "what is left of today" and starts at now. This answers
    "when could I meet you", which must start at a civilised hour and must
    not run past the end of what the calendar can see. Anything past the
    cache horizon is simply not offered -- an unknown slot must never be
    presented to a professor as an available one.
    """
    win = calendar_window()
    if not win["ok"]:
        return []
    now = dt.datetime.now().astimezone()
    out = []
    for n in range(days + 1):
        day = (now + dt.timedelta(days=n)).date()
        start = dt.datetime.combine(day, dt.time(DAY_STARTS), tzinfo=now.tzinfo)
        end = dt.datetime.combine(day, dt.time(DAY_ENDS), tzinfo=now.tzinfo)
        start = max(start, now)
        if start >= end or end > win["horizon"]:
            continue
        for g in gaps(win["events"], start):
            gs = dt.datetime.fromisoformat(g["start"])
            if gs.date() != day or g["minutes"] < min_min:
                continue
            out.append({"start": g["start"], "end": g["end"],
                        "minutes": g["minutes"],
                        "label": gs.strftime("%a %-d %b %-I:%M%p")
                                   .replace("AM", "am").replace("PM", "pm")})
    return out


def courses() -> list[dict]:
    """Class metadata, read from the class.md files themselves.

    The syllabus record is already the source of truth for what a class is
    called and how it's graded; duplicating that into code would just give it
    somewhere to go stale.
    """
    out = []
    root = config.LIFE / "initiatives" / "school"
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        f = d / "class.md"
        if not f.exists():
            continue
        meta = {"slug": d.name, "code": d.name, "name": d.name}
        lines = f.read_text().split("\n")
        if lines and lines[0].strip() == "---":
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
        out.append(meta)
    return out


def school() -> dict:
    """Everything, every class, the whole semester — done and not done.

    Deliberately not filtered by the horizon. The horizon exists so `now`
    answers one question well; this view exists for the opposite need, which
    is seeing the shape of a term at once.
    """
    meta = {c["slug"]: c for c in courses()}
    # A form is what makes something an assignment: it came off a syllabus or
    # off Moodle. "email the professor" is a task about a class, not a thing
    # the class assigned, and it does not belong on a turn-in record.
    items = [i for i in project.all_items()
             if i["track"] == "commit" and i.get("course") and i.get("form")]

    buckets: dict = {}
    for it in items:
        key = it.get("course") or "unfiled"
        buckets.setdefault(key, []).append(it)

    out = []
    for key in sorted(buckets, key=lambda k: (k == "unfiled", k)):
        rows = sorted(buckets[key],
                      key=lambda i: (i.get("due") or "9999", i["body"]))
        if not any(r["state"] != "dropped" for r in rows):
            continue        # a bucket of only-dropped things is not a class
        rows = [r for r in rows if r["state"] != "dropped"]
        m = meta.get(key, {})
        done = [r for r in rows if r["state"] == "done"]
        out.append({
            "code": m.get("code", key),
            "name": m.get("name", key if key != "unfiled" else "not filed to a class"),
            "slug": key,
            "instructor": m.get("instructor"),
            "meets": m.get("meets"),
            "done": len(done),
            "total": len(rows),
            "items": [{
                "id": skills.short_id(i["id"]), "body": i["body"],
                "due": i.get("due"), "target": rank.work_by(i),
                "form": i.get("form"), "course": i.get("course"),
                "state": i["state"], "closed_at": i.get("closed_at"),
                "dormant": rank.dormant(i) if i["state"] == "open" else False,
            } for i in rows],
        })
    days: dict = {}
    undated = []
    for c in out:
        for it in c["items"]:
            row = dict(it, code=c["code"], slug=c["slug"])
            if it["due"]:
                days.setdefault(it["due"], []).append(row)
            else:
                undated.append(row)

    order = {"exam": 0, "project": 1, "homework": 2, "exercise": 3,
             "reading": 4, "admin": 5}
    timeline = [{"date": d,
                 "items": sorted(days[d], key=lambda r: (order.get(r["form"], 9),
                                                         r["code"]))}
                for d in sorted(days)]

    return {"classes": out, "timeline": timeline, "undated": undated,
            "palette": {c["slug"]: PALETTE[i % len(PALETTE)]
                        for i, c in enumerate(out)},
            "total_open": sum(1 for i in items if i["state"] == "open"),
            "total_done": sum(1 for i in items if i["state"] == "done")}


# ---------------------------------------------------------------- mail block

MAIL_NEEDS = ("meeting", "reply_needed", "deadline")
FYI_SHOWN = 60         # collapsed behind a disclosure triangle either way


def mail_block() -> dict:
    """The mail tab's data.

    This is the only region of today.json written by a stranger, so it is
    flagged untrusted and every string in it has already been stripped and
    length-capped in triage._clean before it got here. The renderer must use
    textContent, never innerHTML.

    Sorted oldest first inside `needs`. That is how the tone law is honoured
    structurally: the sort surfaces what has been sitting, the row prints its
    age, and no sentence anywhere names why it has been sitting.
    """
    from . import connectors, mail, triage
    if not mail.configured():
        return {"state": "off", "needs": [], "fyi": [], "hidden": {},
                "note": "mail isn't connected"}

    cache = {triage.handle(m): m for m in connectors.mail_cache()}
    verdicts = triage.verdicts()
    done = triage.resolved()
    now = dt.datetime.now().astimezone()
    needs, fyi, resolved = [], [], []

    for h, m in cache.items():
        v = verdicts.get(h)
        try:
            age = (now - dt.datetime.fromisoformat(m["date"])).days
        except (KeyError, TypeError, ValueError):
            age = 0
        mid = (m.get("message_id") or "").strip("<>")
        row = {
            "h": h,
            "from": (m.get("from") or "").split("<")[0].strip()[:80],
            "addr": m.get("from_addr"),
            "subject": (m.get("subject") or "")[:120],
            "at": m.get("date"), "age_days": max(0, age),
            "unread": bool(m.get("unread")),
            "verified": bool(m.get("verified")),
            "vouched": bool(m.get("vouched")),
            # An unjudged row shows its real subject. A triage outage should
            # look like your inbox, never like an empty tab.
            "kind": (v or {}).get("kind", "unjudged"),
            "gist": (v or {}).get("gist", ""),
            "task": (v or {}).get("task") or None,
            "wants_time": bool((v or {}).get("wants_time")),
            "drafted_at": store_get(f"mail_drafted:{h}"),
            "open": (f"https://mail.google.com/mail/u/0/#search/"
                     f"rfc822msgid:{urllib.parse.quote(mid)}" if mid else None),
            "reply_line": f"draft {h} — say ...",
        }
        row["resolved_at"] = done.get(h)
        if row["resolved_at"]:
            # Handled. Hidden from both lists, still in the cache and still
            # in the audit -- resolving is not deleting.
            resolved.append(row)
        elif row["kind"] in MAIL_NEEDS:
            needs.append(row)
        else:
            fyi.append(row)

    needs.sort(key=lambda r: r["at"] or "")
    fyi.sort(key=lambda r: r["at"] or "", reverse=True)
    st = connectors.status("triage") or {}
    return {
        "state": "ok" if st.get("ok") else "stale",
        "note": st.get("note", ""),
        "untrusted": True, "render": "text",
        "needs": needs, "fyi": fyi[:FYI_SHOWN], "more": max(0, len(fyi) - FYI_SHOWN),
        "resolved": resolved[:FYI_SHOWN],
        "hidden": triage.cut_counts(),
        # What the machine cut, so you can look at it and pull something back.
        # Subjects and senders only -- this is an audit list, not a mailbox.
        "cut": triage.cut_list(),
        "muted": triage.muted(), "vouched": triage.vouched(),
        "calendar_seen_through": (calendar_window().get("horizon") or now).isoformat()[:10],
    }


def store_get(k):
    from . import store
    return store.kv_get(k)


def today() -> dict:
    now = dt.datetime.now().astimezone()
    live, alarms, _ = project.fold()
    ranked = rank.rank(live)

    closed_today = []
    for ev in __import__("idioteque.events", fromlist=["events"]).read():
        if ev.get("kind") not in ("done", "drop"):
            continue
        if ev.get("ts", "")[:10] != now.date().isoformat():
            continue
        closed_today.append({"id": skills.short_id(ev.get("ref") or ""),
                             "action": ev["kind"], "at": ev["ts"][11:16]})

    cal = connectors.calendar_cache()
    today_iso = now.date().isoformat()
    return {
        "generated": now.isoformat(),
        "date": today_iso,
        "top": _item(ranked[0][2], ranked[0][0], ranked[0][1]) if ranked else None,
        "commitments": [_item(i, s, w) for s, w, i in ranked],
        "coming_up": [_item(i) for i in rank.coming_up(live)],
        "school": school(),
        "ideas": [_item(i) for i in live if i["track"] == "idea"],
        "closed_today": closed_today,
        "cap": {"live": rank.commit_count(live), "max": config.ACTIVE_CAP},
        "alarms": [{"at": a["at"], "body": a["body"]} for a in alarms
                   if a["at"][:10] == today_iso],
        "gaps": gaps(cal, now),
        "free_now": free_now(cal, now),
        "calendar_today": [e for e in cal if (e.get("start") or "")[:10] == today_iso],
        "body": connectors.whoop_today(),
        "health": body.block(connectors.whoop_today(), today_iso),
        "mail": mail_block(),
        "connectors": {n: connectors.status(n)
                       for n in ("calendar", "coursework", "whoop",
                                 "sync", "web", "outbox", "backup",
                                 "mail", "triage")},
    }


def write() -> dict:
    """Atomic: the page must never read a half-written file."""
    payload = today()
    config.STATE.mkdir(parents=True, exist_ok=True)
    tmp = config.STATE / "today.json.tmp"
    tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
    tmp.replace(config.STATE / "today.json")
    return payload
