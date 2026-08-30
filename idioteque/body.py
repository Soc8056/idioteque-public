"""The physical side of the ledger: what was eaten, what was lifted, what the
scale said.

Three event kinds and one fold. The shape is project.fold()'s — read the
ledger forward, let `undo` erase, hand the page a rendering rather than a
query interface. Nothing in this module decides anything: bulk-plan.md
decided it. The targets are config and the verdicts are arithmetic against
them.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict

from . import config, events, skills

KINDS = ("ate", "lifted", "weighed")

# The week's split, from the plan. Mon/Tue/Wed/Fri/Sat lift; Thu and Sun are
# the two easy runs that hold conditioning while calories go to growth.
# Python's weekday(): Monday is 0.
SPLIT = {0: "push", 1: "pull", 2: "legs", 3: "run",
         4: "upper", 5: "lower", 6: "run"}


def _fold() -> list[dict]:
    """Every body event, with the undone ones removed.

    `undo` already means "this never happened" everywhere else in the ledger
    (project.py). A mis-tapped meal is exactly that, so it reuses the kind
    rather than inventing a delete the append-only law would have to forgive.
    """
    rows, undone = [], set()
    for ev in events.read():
        k = ev.get("kind")
        if k == "undo" and ev.get("ref"):
            undone.add(ev["ref"])
        elif k in KINDS:
            rows.append(ev)
    return [e for e in rows if e["id"] not in undone]


def _day(ev) -> str:
    return (ev.get("ts") or "")[:10]


# ---------------------------------------------------------------- food

def food(rows, today_iso) -> dict:
    eaten = [{"id": skills.short_id(e["id"]), "at": e["ts"][11:16],
              "label": e["payload"].get("label", "food"),
              "kcal": int(e["payload"].get("kcal") or 0),
              "protein": int(e["payload"].get("protein") or 0)}
             for e in rows if e["kind"] == "ate" and _day(e) == today_iso]
    eaten.sort(key=lambda r: r["at"])

    by_day = defaultdict(int)
    for e in rows:
        if e["kind"] == "ate":
            by_day[_day(e)] += int(e["payload"].get("kcal") or 0)

    d0 = dt.date.fromisoformat(today_iso)
    week = [{"date": (d0 - dt.timedelta(days=i)).isoformat(),
             "kcal": by_day.get((d0 - dt.timedelta(days=i)).isoformat(), 0)}
            for i in range(6, -1, -1)]
    # Yesterday backwards: today is still being written and would drag the
    # average down all morning for no reason.
    done = [d["kcal"] for d in week[:-1] if d["kcal"] > 0]

    return {"kcal": sum(r["kcal"] for r in eaten),
            "protein": sum(r["protein"] for r in eaten),
            "kcal_target": config.KCAL_TARGET,
            "protein_target": config.PROTEIN_TARGET,
            "entries": eaten,
            "week": week,
            "avg7": round(sum(done) / len(done)) if done else None}


# ---------------------------------------------------------------- training

def training(rows, today_iso) -> dict:
    """Today's session, and per exercise what you did last time.

    Double progression is only progression if the last number is in front of
    you. The plan says this out loud for the calisthenics work: leverage-based
    progression drifts invisibly when nobody writes it down.
    """
    last, todays = {}, {}
    for e in rows:
        if e["kind"] != "lifted":
            continue
        ex = (e["payload"].get("ex") or "").strip()
        if not ex:
            continue
        row = {"date": _day(e), "sets": e["payload"].get("sets") or [],
               "id": skills.short_id(e["id"])}
        if row["date"] == today_iso:
            todays[ex] = row              # a re-log replaces; latest wins
        elif not last.get(ex) or row["date"] > last[ex]["date"]:
            last[ex] = row

    # Every session in the last 60 days, for the "have you actually been
    # going" answer that a single day cannot give.
    cutoff = (dt.date.fromisoformat(today_iso) - dt.timedelta(days=60)).isoformat()
    sessions = sorted({_day(e) for e in rows
                       if e["kind"] == "lifted" and _day(e) >= cutoff})

    return {"day": SPLIT[dt.date.fromisoformat(today_iso).weekday()],
            "last": last, "today": todays, "sessions": sessions}


# ---------------------------------------------------------------- the scale

def _monday(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def weight(rows, today_iso) -> dict:
    """Weigh-ins, weekly averages, and the one decision they feed.

    The plan's loop: average the week, and if it has not moved in two weeks,
    add 250 calories. Single days are noise larger than a week of real gain,
    so nothing here ever reports a day-to-day change as a trend.
    """
    ws = sorted(({"date": _day(e), "lb": float(e["payload"]["lb"])}
                 for e in rows
                 if e["kind"] == "weighed" and e["payload"].get("lb")),
                key=lambda r: r["date"])

    buckets = defaultdict(list)
    for w in ws:
        buckets[_monday(w["date"])].append(w["lb"])
    weeks = [{"week": k, "n": len(v), "avg": round(sum(v) / len(v), 1)}
             for k, v in sorted(buckets.items())]

    # A week only counts as measured at three weigh-ins; the plan asks for
    # 3-4 and two readings can disagree by more than a week of gain.
    solid = [w for w in weeks if w["n"] >= 3]
    verdict, why = None, None
    if len(solid) >= 3:
        now, then = solid[-1]["avg"], solid[-3]["avg"]
        if now - then < 0.5:
            verdict = "add"
            why = (f"{then} → {now} lb over two weeks. That is flat. "
                   f"Add 250 calories and hold the new number for two more.")
        else:
            verdict = "hold"
            why = f"{then} → {now} lb over two weeks. It is working; change nothing."
    elif solid:
        need = 3 - len(solid)
        verdict = "wait"
        why = (f"{need} more full week{'s' if need > 1 else ''} of weigh-ins "
               f"before the average can say anything.")
    else:
        verdict = "wait"
        why = "three weigh-ins in a week is what makes an average. Start there."

    return {"recent": ws[-14:], "weeks": weeks[-8:],
            "latest": ws[-1] if ws else None,
            "start_lb": config.WEIGHT_START_LB,
            "goal_lb": config.WEIGHT_GOAL_LB,
            "verdict": verdict, "why": why}


# ---------------------------------------------------------------- readiness

def readiness(b) -> dict:
    """How hard today is allowed to be.

    WHOOP's own bands are green >= 67, yellow 34-66, red < 34. Sleep is folded
    in because a green recovery on five hours is a number, not a licence — and
    an unknown recovery is reported as unknown rather than quietly inheriting
    yesterday's, which is the one failure mode that would get you hurt.
    """
    if not b or b.get("recovery") is None:
        return {"band": "unknown", "verb": "train off feel",
                "line": "no recovery score for today yet. Run the session as "
                        "written, leave the top set alone, and don't let a "
                        "missing number argue you into a max."}
    r, s = b["recovery"], b.get("sleep_perf")
    if r < 34:
        return {"band": "red", "verb": "deload today",
                "line": f"{r:.0f}% recovery. This is a deload day whether you "
                        f"planned one or not — two thirds the sets, nothing "
                        f"near failure, no PR attempts."}
    if r < 67:
        return {"band": "yellow", "verb": "train, don't test",
                "line": f"{r:.0f}% recovery. Do the work as written and leave "
                        f"two reps in reserve on the compounds. Today is for "
                        f"volume, not for finding out what you can do."}
    if s is not None and s < 60:
        return {"band": "yellow", "verb": "train, don't test",
                "line": f"{r:.0f}% recovery but only {s:.0f}% sleep. The "
                        f"recovery score is ahead of the sleep behind it — "
                        f"take the sets, skip the top single."}
    return {"band": "green", "verb": "go",
            "line": f"{r:.0f}% recovery. Green. Top of the rep range, add "
                    f"weight anywhere you hit it last time, and this is the "
                    f"day to attack the lift you have been stalling on."}


# ---------------------------------------------------------------- the block

def block(whoop, today_iso) -> dict:
    rows = _fold()
    return {"food": food(rows, today_iso),
            "training": training(rows, today_iso),
            "weight": weight(rows, today_iso),
            "readiness": readiness(whoop)}
