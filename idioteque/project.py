"""Projections: fold the ledger into the current picture.

Pure (LED-4): identical ledger -> identical output. Derived, never stored
as truth. Also reads initiative tiers from the life repo.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from . import config, events


def _ts(ev):
    try:
        return dt.datetime.fromisoformat(ev["ts"])
    except (KeyError, ValueError):
        return dt.datetime.now().astimezone()


def fold(evs: list[dict] | None = None):
    """Returns (items, alarms, cap_noted_dates)."""
    evs = events.read() if evs is None else evs
    items, alarms, cap_noted = {}, {}, set()
    closed, undone = {}, set()

    for ev in evs:
        k, ref, p = ev["kind"], ev.get("ref"), ev.get("payload", {})
        if k in ("capture", "idea"):
            items[ev["id"]] = {
                "id": ev["id"], "body": p.get("body", ""),
                "track": "idea" if k == "idea" else "commit",
                "born": _ts(ev), "touched": _ts(ev), "moved": False,
                "due": p.get("due"), "target": p.get("target"),
                "course": p.get("course"), "form": p.get("form"),
                "who": p.get("who"),
                "size": p.get("size"), "area": p.get("area"),
                "source": ev.get("source", "?"),
            }
        elif k == "undo":
            undone.add(ref)
        elif k in ("done", "drop"):
            closed[ref] = k
        elif k == "reopen":
            # "Nothing is deleted, undo always works" was true for a mislogged
            # capture and false for a closed item until now. On 24 Aug the
            # agent dropped a real task three times over and there was no way
            # back. Append-only: this is a new event, not an edit.
            closed.pop(ref, None)
        elif k == "park" and ref in items:
            items[ref]["track"] = "idea"
            items[ref]["touched"] = _ts(ev)
        elif k == "touch" and ref in items:
            items[ref].update(touched=_ts(ev), moved=True)
        elif k == "clarify" and ref in items:
            # `body` is patchable because an importer can be wrong about the
            # words as easily as about the date — a Moodle summary arrived as
            # "C &amp\; Q Board ... is due", HTML entity, iCal escape and a
            # duplicated due date all at once. Correcting it is still append
            # only: the original capture stays in the ledger and this is one
            # more event on top of it.
            for f in ("body", "due", "target", "course", "form", "who", "size", "area", "track"):
                if p.get(f) is not None:
                    items[ref][f] = p[f]
            items[ref].update(touched=_ts(ev), moved=True)
        elif k == "alarm.set":
            alarms[ev["id"]] = {"id": ev["id"], "at": p["at"],
                                "body": p["body"], "ref": ref, "fired": False}
        elif k == "alarm.fired" and ref in alarms:
            alarms[ref]["fired"] = True
        elif k == "alarm.cancel" and ref in alarms:
            alarms.pop(ref)
        elif k in ("done", "drop"):
            pass
        elif k == "ranking.miss" and ref in items:
            # "not this" is the correction signal the whole design rests on:
            # nobody can specify their priorities upfront, but a wrong answer
            # is recognisable in one second. Recorded, never destructive.
            items[ref].setdefault("misses", []).append(_ts(ev))
        elif k == "cap.noted":
            cap_noted.add(p.get("date"))

    live = [it for i, it in items.items() if i not in closed and i not in undone]
    # an alarm whose referenced item closed self-cancels (CH-4)
    pending = [a for a in alarms.values()
               if not a["fired"] and (a["ref"] is None or a["ref"] not in closed)]
    return live, pending, cap_noted


_NOISE = {"a", "an", "the", "to", "for", "about", "with", "on", "at", "in",
          "of", "and", "my", "me", "i", "is", "it", "that", "this", "do",
          "get", "go", "need", "gotta", "have", "some"}


def _shape(body: str) -> tuple[str, frozenset]:
    """Normalised form + meaningful word set. Punctuation and filler are
    dropped so 'email the advisor about registration!' and 'email advisor
    about registration' land in the same place."""
    keep = "".join(c if c.isalnum() or c.isspace() else " " for c in body.lower())
    words = keep.split()
    meaningful = frozenset(w for w in words if w not in _NOISE)
    return " ".join(words), meaningful


def near_duplicate(body: str, live=None, threshold: float = 0.82):
    """The live item this capture is probably a repeat of, or None.

    Capture is never blocked by this — the law is that capture never asks
    and never fails. This exists so the reply can *mention* it, which is
    what stops a duplicate surviving unnoticed for a week the way
    'email advisor about registration' did in August 2026.
    """
    import difflib
    import re

    if live is None:
        live = fold()[0]
    norm, words = _shape(body)
    if not norm:
        return None
    nums = re.findall(r"\d+", norm)
    best, best_score = None, 0.0
    for it in live:
        if it.get("track") != "commit":
            continue
        o_norm, o_words = _shape(it["body"])
        if norm == o_norm:
            return {"item": it, "score": 1.0, "why": "identical"}
        # Numbers are the whole meaning. "read chapter 3" and "read chapter 4"
        # score 0.93 on string similarity and are completely different pieces
        # of work; so does "problem set 2" against "problem set 3". If the
        # digits differ at all, these are not the same thing.
        if nums != re.findall(r"\d+", o_norm):
            continue
        if words and o_words:
            overlap = len(words & o_words) / len(words | o_words)
        else:
            overlap = 0.0
        ratio = difflib.SequenceMatcher(None, norm, o_norm).ratio()
        score = max(overlap, ratio)
        if score > best_score:
            best, best_score = it, score
    if best is not None and best_score >= threshold:
        return {"item": best, "score": round(best_score, 3),
                "why": "same wording" if best_score > 0.95 else "very similar"}
    return None


def all_items(evs=None):
    """Every captured item that ever existed, with what became of it.

    fold() answers "what is live", which is the right question for ranking and
    the wrong one for a semester view: a turn-in record is mostly made of
    things you already handed in. Closed items keep their state and the date
    they closed.
    """
    evs = events.read() if evs is None else evs
    live, _, _ = fold(evs)
    by_id = {i["id"]: dict(i, state="open", closed_at=None) for i in live}

    seeds, closed, undone = {}, {}, set()
    # Corrections to a CLOSED item were being dropped on the floor: the rebuild
    # below reads the original capture payload, so re-filing something you had
    # already handed in left the turn-in record showing the old class forever.
    # fold() has always applied these; the semester view simply never did.
    patches: dict[str, dict] = {}
    for ev in evs:
        k, ref, p = ev["kind"], ev.get("ref"), ev.get("payload", {})
        if k in ("capture", "idea"):
            seeds[ev["id"]] = ev
        elif k == "clarify" and ref:
            patch = patches.setdefault(ref, {})
            for f in ("body", "due", "target", "course", "form", "who",
                      "size", "area", "track"):
                if p.get(f) is not None:
                    patch[f] = p[f]
        elif k in ("done", "drop"):
            closed[ref] = (k, ev["ts"])
        elif k == "reopen":
            closed.pop(ref, None)
        elif k == "undo":
            undone.add(ref)

    for eid, ev in seeds.items():
        if eid in by_id or eid in undone:
            continue
        p = ev.get("payload", {})
        state, ts = closed.get(eid, (None, None))
        by_id[eid] = {
            "id": eid, "body": p.get("body", ""),
            "track": "idea" if ev["kind"] == "idea" else "commit",
            "born": _ts(ev), "touched": _ts(ev), "moved": False,
            "due": p.get("due"), "target": p.get("target"),
            "course": p.get("course"), "form": p.get("form"),
                "who": p.get("who"),
            "size": p.get("size"), "area": p.get("area"),
            "source": ev.get("source", "?"),
            "state": "done" if state == "done" else "dropped" if state else "open",
            "closed_at": ts,
        }
        by_id[eid].update(patches.get(eid, {}))
    return list(by_id.values())


def known_ids() -> set:
    return {ev["id"] for ev in events.read()}


def initiatives() -> dict:
    """initiatives/<slug>/initiative.md frontmatter. Tier is the only
    hand-ranked value in the system (REPO-2)."""
    out = {}
    root = config.LIFE / "initiatives"
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        f = d / "initiative.md"
        if not f.exists():
            continue
        meta = {"slug": d.name, "name": d.name, "tier": 2, "status": "active"}
        lines = f.read_text().split("\n")
        if lines and lines[0].strip() == "---":
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
        try:
            meta["tier"] = int(meta["tier"])
        except (ValueError, TypeError):
            meta["tier"] = 2
        out[d.name] = meta
    return out


def initiative_last_touch(live_items) -> dict:
    """Most recent touch per initiative area — feeds the fairness layer."""
    out = {}
    for it in live_items:
        a = it.get("area")
        if a:
            cur = out.get(a)
            if cur is None or it["touched"] > cur:
                out[a] = it["touched"]
    return out
