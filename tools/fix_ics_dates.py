"""Correct due dates that the old UTC-blind ICS parser got a day late.

  python3 tools/fix_ics_dates.py          # show what would change
  python3 tools/fix_ics_dates.py --apply  # write the corrections

Until 28 Aug the ICS parser read the first eight characters of a timestamp.
Moodle writes deadlines in UTC, so a Sunday 23:59 deadline is 20260831T035900Z
and that read as Monday. Every assignment in the system was a day late.

The ordinary path for an upstream date change is conflict.detected -- surface
it, never silently rewrite (CON-5). That is right when MOODLE moved a
deadline and wrong here: nothing moved, we simply read it wrong, and asking
the user to adjudicate two dozen conflicts we created would be making our bug
their work. So this appends a `clarify` per item instead, which is the same
append-only correction the fold already understands, and says so in the note.
"""

from __future__ import annotations

import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from idioteque import connectors, events, project   # noqa: E402


def main(apply: bool = False) -> int:
    url = os.environ.get("MOODLE_ICS_URL", "")
    if not url:
        print("MOODLE_ICS_URL isn't set — nothing to check")
        return 1
    body = urllib.request.urlopen(url, timeout=30).read().decode("utf-8", "replace")
    correct = {e["uid"]: e["date"] for e in connectors._parse_ics(body)}

    seen = connectors._kv_get("ics_seen", {})
    live, _, _ = project.fold()
    by_id = {it["id"]: it for it in live}

    changes = []
    for uid, rec in seen.items():
        good = correct.get(uid)
        if not good or good == rec.get("due"):
            continue
        it = by_id.get(rec.get("id"))
        changes.append((uid, rec, good, it))

    if not changes:
        print("nothing to correct — every stored date already matches the feed")
        return 0

    print(f"{len(changes)} item(s) stored a day off:\n")
    for uid, rec, good, it in changes:
        body_txt = (it or {}).get("body", "(closed or dropped)")[:46]
        state = "" if it else "   [not live — ledger only]"
        print(f"  {body_txt:46} {rec.get('due')} -> {good}{state}")

    if not apply:
        print("\nnothing written. re-run with --apply to correct them.")
        return 0

    known = project.known_ids()
    written = 0
    for uid, rec, good, it in changes:
        if it:
            events.append("clarify", "fix:ics-utc", ref=rec["id"], known_ids=known,
                          due=good,
                          note="ICS timestamps are UTC; the old parser read the "
                               "UTC date, so this was a day late")
            written += 1
        rec["due"] = good
    connectors._kv_set("ics_seen", seen)
    print(f"\ncorrected {written} live item(s); ics_seen re-baselined so the "
          f"next pull sees no conflict.")
    return 0


if __name__ == "__main__":
    sys.exit(main("--apply" in sys.argv))
