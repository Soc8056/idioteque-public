"""What the machine cut threw away, and why.

  python3 tools/mail_cut.py [days]

Every other property of this feature is a unit test. This one is not, and it
is the only way to find out whether the cut is actually right: run it over a
few weeks of real mail and read all of it once, by hand. If it removed
something that deserved a reply, the RULE is wrong -- and no amount of prompt
work fixes a rule.

Runs with the model completely uninvolved. Nothing is written.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from idioteque import connectors, mail, triage      # noqa: E402


def main(days: int = 7) -> int:
    if not mail.configured():
        print("mail isn't configured — set MAIL_USER and MAIL_APP_PASSWORD")
        return 1
    msgs = mail.recent(days=days, limit=200)
    known = triage.known_senders()
    keep, cut = triage.machine_cut(msgs, known)
    kept = {triage.handle(m) for m in keep}

    print(f"{len(msgs)} messages over {days} days\n"
          f"{len(keep)} kept, {sum(cut.values())} cut\n"
          f"cut by reason: {cut}\n")

    print("=" * 78)
    print("CUT — read this part. anything here that deserved an answer is a bug.")
    print("=" * 78)
    seen = set()
    for m in msgs:
        h = triage.handle(m)
        if h in kept:
            continue
        if h in seen:
            continue
        seen.add(h)
        why = []
        if m.get("bulk"):
            why.append("bulk:" + ",".join(m["bulk"])[:44])
        if not m.get("direct"):
            why.append("not addressed to you")
        print(f"  {m['from'][:36]:36} | {(m['subject'] or '')[:38]:38}")
        print(f"      {'; '.join(why) or 'other'}")

    print()
    print("=" * 78)
    print("KEPT")
    print("=" * 78)
    for m in keep:
        v = "vouched" if m.get("vouched") else "       "
        print(f"  {v} | {m['from'][:36]:36} | {(m['subject'] or '')[:38]}")

    print(f"\n{len(known)} vouched senders (written to, or teaching you this term)")
    return 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 7))
