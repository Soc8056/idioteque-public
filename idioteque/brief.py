"""Renderers: /now, /brief, and the pushed morning brief. Pure code — these
must work with the model down (LAW-7) and they are the templated fallback
when a model reply fails validation.

Tone rules apply in code too: facts with dates, no diagnosis, no overdue
language — states are live/closed/dropped/parked (LAW-2, LAW-4).
"""

from __future__ import annotations

import datetime as dt

from . import config, events, project, rank


def render_now(minutes: int | None = None) -> str:
    ranked = rank.rank(budget_min=minutes)
    n = rank.commit_count()
    L = []
    if minutes:
        L.append(f"{minutes} minutes:")
    if not ranked:
        if n:
            L.append(f"nothing fits that window. {n} live total — /now for all.")
        else:
            L.append("nothing live. text me anything to capture it.")
        return "\n".join(L)

    _, why, top = ranked[0]
    L.append(f"→ {top['body']}")
    if why:
        L.append("   " + ", ".join(why))
    rest = ranked[1:6]
    if rest:
        L.append("")
        L.append("also live:")
        for _, _, it in rest:
            tag = f"  ({it['due'][5:]})" if it.get("due") else (
                  f"  ({it['who']})" if it.get("who") else "")
            L.append(f"• {it['body']}{tag}")
    if len(ranked) > 6:
        L.append(f"…and {len(ranked) - 6} more — 'list commitments' for all")
    soon = rank.coming_up()
    if soon:
        nxt = rank.work_by(soon[0]) or soon[0].get("due")
        when = ""
        if nxt:
            try:
                d = (dt.date.fromisoformat(nxt) - dt.date.today()).days
                when = f", next in {d}d"
            except ValueError:
                pass
        L.append("")
        # a count, never a list — the whole point of the horizon is that a term
        # of coursework is one line until it is actually near
        L.append(f"coming up: {len(soon)}{when} — 'what's coming up' to see them")
    L.append("")
    L.append(f"{n}/{config.ACTIVE_CAP} commitments")
    return "\n".join(L)


def render_brief() -> str:
    live, alarms, _ = project.fold()
    ranked = rank.rank()
    today = dt.date.today()
    week = today + dt.timedelta(days=7)
    L = [today.strftime("%A, %B %-d")]

    if ranked:
        _, why, top = ranked[0]
        L.append("")
        L.append(f"start with: {top['body']}")
        if why:
            L.append("   " + ", ".join(why))
    else:
        L.append("")
        L.append("nothing live.")

    due = []
    for it in (i for i in live if i["track"] == "commit" and i.get("due")):
        try:
            d = dt.date.fromisoformat(it["due"])
            if d <= week:
                due.append((d, it))
        except ValueError:
            pass
    if due:
        L.append("")
        L.append("this week:")
        for d, it in sorted(due, key=lambda x: x[0]):
            L.append(f"• {d.strftime('%a')} — {it['body']}")

    soon = rank.coming_up(live)
    if soon:
        L.append("")
        L.append(f"coming up: {len(soon)} beyond the next {config.HORIZON_DAYS} days")

    waiting = [i for i in live if i["track"] == "commit" and i.get("who")]
    if waiting:
        L.append("")
        L.append("people waiting:")
        for it in waiting:
            days = (dt.datetime.now().astimezone() - it["touched"]).days
            age = f", untouched {days}d" if days >= config.STALE_DAYS else ""
            L.append(f"• {it['who']} — {it['body']}{age}")

    todays = [a for a in alarms
              if a["at"][:10] == today.isoformat()]
    if todays:
        L.append("")
        L.append("today's alarms:")
        for a in sorted(todays, key=lambda x: x["at"]):
            L.append(f"• {a['at'][11:16]} — {a['body']}")

    # P-49: say what wasn't checked; absence != failure (F-16)
    from . import connectors
    w = connectors.whoop_today()
    if w:
        def _n(v):
            # recovery comes back as 58.0; nobody reads a percentage to one
            # decimal place, and this is a line you see every morning
            return int(v) if float(v) == int(v) else round(float(v), 1)

        bits = [f"recovery {_n(w['recovery'])}%" if w.get('recovery') is not None else None,
                f"sleep {_n(w['sleep_perf'])}%" if w.get('sleep_perf') is not None else None,
                f"strain {_n(w['strain'])}" if w.get('strain') is not None else None]
        L.append("")
        L.append("body: " + ", ".join(b for b in bits if b))
    notes = []
    for name, label in (("whoop", "whoop"), ("coursework", "moodle"), ("sync", "sync")):
        st = connectors.status(name)
        if st is None:
            continue
        if not st.get("ok"):
            notes.append(f"{label} pull failing: {st.get('note','')[:60]}")
        elif st.get("note") == "not configured":
            notes.append(f"{label} not set up yet")
    if notes:
        L.append("")
        L.append("(" + " · ".join(notes) + ")")
    return "\n".join(L)


def morning_push():
    """Entry point for the systemd timer."""
    from . import tg
    text = render_brief()
    (config.STATE).mkdir(parents=True, exist_ok=True)
    (config.STATE / "brief.md").write_text(text + "\n")
    for chat_id in config.ALLOWLIST:
        tg.send(chat_id, text)


PREALERT_MIN = 30        # how far ahead of a meeting to speak
PREALERT_WINDOW = 6      # minutes of slack, so a late tick still fires


def _where(ev: dict) -> str:
    if ev.get("link"):
        return ev["link"]
    if ev.get("location"):
        return ev["location"]
    return "no location set"


def prealert_tick():
    """Text 30 minutes before something on the calendar.

    Reads the cache rather than the ledger on purpose: a cancelled meeting
    vanishes from the cache and simply never fires, and a moved one fires at
    its new time. There is nothing to prune because nothing was scheduled.
    """
    from . import connectors, store, tg
    now = dt.datetime.now().astimezone()
    sent = set(store.kv_get("prealerted", []) or [])
    still = set()
    fired = 0

    for ev in connectors.calendar_cache():
        if ev.get("all_day") or not ev.get("start"):
            continue
        try:
            start = dt.datetime.fromisoformat(ev["start"])
        except ValueError:
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=now.tzinfo)
        if start < now:
            continue
        token = f"{ev['id']}@{ev['start']}"     # a moved event is a new token
        still.add(token)
        if token in sent:
            continue
        mins = (start - now).total_seconds() / 60
        if not (PREALERT_MIN - PREALERT_WINDOW <= mins <= PREALERT_MIN):
            continue

        line = f"{ev['title']} in {int(round(mins))} min — {_where(ev)}"
        if ev.get("who"):
            line += "\nwith " + ", ".join(ev["who"][:4])
        for chat_id in config.ALLOWLIST:
            tg.send(chat_id, line)
        sent.add(token)
        fired += 1

    # keep only tokens for events still ahead of us; the set can't grow forever
    store.kv_set("prealerted", sorted(sent & still))
    return fired


def alarm_tick():
    """Entry point for the per-minute timer. Fires due alarms, self-prunes,
    and speaks 30 minutes before anything on the calendar."""
    from . import tg
    _, alarms, _ = project.fold()
    now = dt.datetime.now().astimezone()
    for a in alarms:
        try:
            at = dt.datetime.fromisoformat(a["at"])
        except ValueError:
            continue
        if at <= now:
            for chat_id in config.ALLOWLIST:
                tg.send(chat_id, f"⏰ {a['body']}")
            events.append("alarm.fired", "scheduler", ref=a["id"],
                          known_ids=project.known_ids())
    try:
        prealert_tick()
    except Exception:                 # a calendar problem must never stop alarms
        import traceback
        traceback.print_exc()
    try:
        from . import publish
        publish.write()               # the page is never more than a minute stale
    except Exception:
        import traceback
        traceback.print_exc()
