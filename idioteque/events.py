"""The ledger. Append-only, content-asserted, tolerant reader.

LAW-6 is enforced here structurally: this module exposes append() and read().
There is no update or delete function to call.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import time
import uuid

from . import config

KINDS = {
    "capture", "idea", "clarify", "touch", "done", "drop", "park", "undo",
    "reopen",
    "alarm.set", "alarm.fired", "alarm.cancel",
    "decision.logged", "conflict.detected", "conflict.resolved",
    "cap.noted", "ranking.miss", "correction", "connector.pull",
    "session.start", "session.end",
    # the body: what was eaten, what was lifted, what the scale said. Undoing
    # one is the existing `undo`, because a mis-tapped meal is exactly what
    # that kind already means everywhere else.
    "ate", "lifted", "weighed",
}

PLACEHOLDERS = {"", "todo", "tbd", "xxx", "..."}


class AssertionFailed(ValueError):
    """Raised with a specific, actionable message (P-11)."""


def uuid7() -> str:
    ms = int(time.time() * 1000)
    val = ((ms & ((1 << 48) - 1)) << 80 | 0x7 << 76
           | random.getrandbits(12) << 64 | 0b10 << 62 | random.getrandbits(62))
    return str(uuid.UUID(int=val))


def now_ts() -> str:
    return dt.datetime.now().astimezone().isoformat()


def _assert_content(kind: str, ref, payload: dict, known_ids: set | None):
    """P-5: cheap content assertions on the write path."""
    if kind not in KINDS:
        raise AssertionFailed(f"unknown event kind {kind!r}; valid: {sorted(KINDS)}")
    body = payload.get("body")
    if kind in ("capture", "idea") and (body is None or body.strip().lower() in PLACEHOLDERS):
        raise AssertionFailed("capture requires a non-placeholder body")
    due = payload.get("due")
    if due:
        d = dt.date.fromisoformat(due)  # raises on junk
        today = dt.date.today()
        if d < today - dt.timedelta(days=config.DUE_PAST_LIMIT_D):
            raise AssertionFailed(f"due {due} is more than a year past; probably a parse error")
        if d > today + dt.timedelta(days=config.DUE_FUTURE_LIMIT_D):
            raise AssertionFailed(f"due {due} is more than two years out; probably a parse error")
    if kind == "alarm.set":
        at = dt.datetime.fromisoformat(payload["at"])
        if at <= dt.datetime.now(at.tzinfo):
            raise AssertionFailed(f"alarm time {payload['at']} is in the past")
        if not payload.get("body"):
            raise AssertionFailed("alarm requires a body")
    if ref is not None and known_ids is not None and ref not in known_ids:
        raise AssertionFailed(f"ref {ref} does not resolve to a known event")


def append(kind: str, source: str, ref: str | None = None,
           known_ids: set | None = None, **payload) -> dict:
    payload = {k: v for k, v in payload.items() if v is not None}
    _assert_content(kind, ref, payload, known_ids)
    ev = {"id": uuid7(), "ts": now_ts(), "kind": kind, "source": source}
    if ref:
        ev["ref"] = ref
    ev["payload"] = payload
    config.LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with open(config.LEDGER, "a") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return ev


def read() -> list[dict]:
    """Tolerant: one bad line never blocks the fold (LED-3)."""
    if not config.LEDGER.exists():
        return []
    out = []
    with open(config.LEDGER) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                if "id" in ev and "kind" in ev:
                    out.append(ev)
            except ValueError:
                continue
    return out
