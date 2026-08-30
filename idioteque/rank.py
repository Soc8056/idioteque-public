"""The ranker. Deterministic, two layers (RANK-1..8).

Layer 1 — item urgency: deadline, people-waiting, momentum, staleness.
Layer 2 — initiative fairness: staleness debt (from cowork), so a domain
with no deadlines still surfaces. Preemption is a filter, never points.

If nothing is eligible: say so. Never invent work.
"""

from __future__ import annotations

import datetime as dt

from . import config, project


def _now():
    return dt.datetime.now().astimezone()


def work_by(it) -> str | None:
    """When you intend to have it done, which is not when it is due.

    A deadline you aim at is a deadline you hit at 11:58pm. The ranker
    schedules against this; `due` stays untouched and is what gets shown,
    because the real date is the one you must never be wrong about.
    """
    if it.get("target"):
        return it["target"]
    if not it.get("due"):
        return None
    try:
        return (dt.date.fromisoformat(it["due"])
                - dt.timedelta(days=config.EARLY_DAYS)).isoformat()
    except ValueError:
        return it.get("due")


def dormant(it, today=None) -> bool:
    """Logged, guaranteed not forgotten, and deliberately out of sight.

    Fifteen homeworks and a term of readings are all real commitments, and
    putting them in `now` in August makes `now` useless in August. Beyond the
    horizon an item does not rank and does not count against the cap; the
    date wakes it, not a review ritual nobody performs.
    """
    today = today or dt.date.today()
    # Measured against the real date, not the aim. "A reading appears two days
    # before it's due" is a statement someone can hold in their head; "two
    # days before a date derived from the date" is not.
    wb = it.get("due") or it.get("target")
    if not wb:
        # Coursework with no date yet — "due TBA" on a syllabus. Recorded so
        # it can't be forgotten, out of `now` because there is nothing to act
        # on until a date exists. Ordinary undated tasks stay live; they're
        # yours to do whenever, which is different.
        return bool(it.get("course"))
    horizon = config.HORIZON_BY_FORM.get(it.get("form"), config.HORIZON_DAYS)
    try:
        return (dt.date.fromisoformat(wb) - today).days > horizon
    except ValueError:
        return False


def missed_today(it, today=None) -> bool:
    """Told "not this" already today.

    Sinks below everything not yet rejected, and stays in the list — a skip is
    "not now", not "never", and the item still has a real deadline. Resets
    overnight, because tomorrow it genuinely might be the right answer.
    """
    today = today or dt.date.today()
    return any(m.date() == today for m in (it.get("misses") or []))


def item_urgency(it, today) -> tuple[float, list[str]]:
    s, why = 0.0, []
    wb = work_by(it)
    dated = False
    if wb:
        try:
            left = (dt.date.fromisoformat(wb) - today).days
            s += max(0.0, config.W_DEADLINE - left * config.W_DECAY)
            dated = True
        except ValueError:
            wb = None

    # The real deadline always leads. Scheduling against a work-by date is
    # what pulls the work earlier; narrating against it hid the only fact that
    # can actually cost a grade — "due today" was reading as "aimed for 3d
    # ago", and something genuinely late as "aimed for 5d ago".
    real = it.get("due")
    if real:
        try:
            d = (dt.date.fromisoformat(real) - today).days
            aim = ""
            if wb and wb != real:
                a = (dt.date.fromisoformat(wb) - today).days
                if d > 1:
                    aim = (", aim for today" if a == 0 else
                           ", aim for tomorrow" if a == 1 else
                           f", aim for {a}d out" if a > 1 else
                           f", you wanted it done {-a}d ago")
            if d < 0:
                why.append(f"DUE {-d}d AGO")
            elif d == 0:
                why.append("DUE TODAY")
            elif d == 1:
                why.append("due tomorrow" + aim)
            elif d <= 10:
                why.append(f"due in {d}d" + aim)
            else:
                why.append(f"due in {d}d")
        except ValueError:
            pass
    elif wb:
        try:
            a = (dt.date.fromisoformat(wb) - today).days
            why.append("aim to finish today" if a == 0
                       else "aim to finish tomorrow" if a == 1
                       else f"aim to finish in {a}d" if a > 0
                       else f"you wanted this done {-a}d ago")
        except ValueError:
            pass

    if it.get("who"):
        s += config.W_WAITING
        w = it["who"].strip()
        # "you is waiting" — the +25 bias exists for someone else being
        # blocked, and reads as nonsense when the someone is you
        why.append("you flagged this" if w.lower() in ("you", "me", "myself")
                   else f"{w} is waiting")
    age = (_now() - it["touched"]).days
    if it.get("moved") and age <= 2:
        s += config.W_MOMENTUM
        why.append("already moving")
    elif age >= config.STALE_DAYS and not dated:
        # Surfacing exists to catch what would otherwise stay invisible. A
        # dated item is not invisible — its date brings it up on its own. Left
        # in, a homework due in six weeks climbs above this week's work purely
        # for having sat there, which is exactly the noise the horizon removes.
        s += config.W_SURFACING
        why.append(f"untouched {age}d")
    return s, why


def fairness_bonus(it, last_touch_by_area) -> float:
    """Initiative staleness x mult, capped. Blank == cap: unknown
    initiatives compete for attention until dates exist (cowork rule)."""
    area = it.get("area")
    if not area:
        return 0.0
    last = last_touch_by_area.get(area)
    days = config.FAIRNESS_CAP if last is None else min(
        (_now() - last).days, config.FAIRNESS_CAP)
    return days * config.FAIRNESS_MULT


def rank(live=None, budget_min: int | None = None):
    """Returns list of (score, reasons, item), best first. Only commitments —
    ideas never rank (they are free by design)."""
    if live is None:
        live, _, _ = project.fold()
    today = dt.date.today()
    commits = [i for i in live if i["track"] == "commit"
               and not dormant(i, today)]
    last_touch = project.initiative_last_touch(commits)
    inits = project.initiatives()

    rows = []
    for it in commits:
        if budget_min and it.get("size"):
            lower = {"s": 0, "m": config.SIZE_S_MAX, "l": config.SIZE_M_MAX}
            if budget_min < lower.get(it["size"], 0):
                continue  # doesn't fit the stated window
        u, why = item_urgency(it, today)
        f = fairness_bonus(it, last_touch)
        if f >= config.FAIRNESS_CAP:  # only narrate real starvation
            why.append(f"{it['area']} has been starving")
        tier = inits.get(it.get("area") or "", {}).get("tier", 2)
        rows.append((u + f, why, it, tier))

    # ties: earlier-stage... at item level: tier, then older capture (RANK-5)
    # A rejection outranks the score: you have already looked at that one.
    rows.sort(key=lambda r: (missed_today(r[2], today), -r[0], r[3], r[2]["born"]))
    return [(s, w, i) for s, w, i, _ in rows]


def commit_count(live=None) -> int:
    """What counts against the cap. Dormant items don't — the cap exists to
    catch sprawl in what you're carrying now, and a term of coursework logged
    in August isn't sprawl, it's foresight."""
    if live is None:
        live, _, _ = project.fold()
    return len([i for i in live if i["track"] == "commit" and not dormant(i)])


def coming_up(live=None, limit: int = 40):
    """The dormant ones, soonest first. Collapsed to a count in the brief and
    on the page; opened when you actually want to plan a week."""
    if live is None:
        live, _, _ = project.fold()
    rows = [i for i in live if i["track"] == "commit" and dormant(i)]
    rows.sort(key=lambda i: (work_by(i) or "9999", i["born"]))
    return rows[:limit]
