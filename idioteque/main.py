"""Entry points.

  python -m idioteque.main serve   — the bot (long-poll loop, systemd service)
  python -m idioteque.main brief   — push the morning brief (timer)
  python -m idioteque.main alarms  — fire due alarms (timer, every minute)
  python -m idioteque.main selftest— offline sanity check
"""

from __future__ import annotations

import datetime as dt
import sys
import time
import traceback

from . import brief, config, connectors, loop, store, tg


def mail():
    """Pull, then judge. If the pull dies the triage is correctly skipped."""
    connectors.mail_pull()
    from . import triage
    triage.run()


def serve():
    if not config.TELEGRAM_TOKEN or not config.ALLOWLIST:
        sys.exit("TELEGRAM_TOKEN and ALLOWLIST_IDS must be set")
    print("idioteque serving", flush=True)
    while True:
        try:
            msgs = tg.receive()
            store.beat()          # a completed poll is the liveness signal
            for msg in msgs:
                try:
                    reply = loop.handle(msg)
                except Exception:
                    traceback.print_exc()
                    reply = ("something broke on my end — logged it. "
                             "/c /now /brief still work.")
                if reply:
                    tg.send(msg["chat_id"], reply)
        except Exception:
            traceback.print_exc()
            time.sleep(5)  # transient-fault retry: backoff, don't die (P-12)


WATCHDOG_STALE_MIN = 12      # long-poll is 50s; 12 min is unambiguous
WATCHDOG_REMIND_H = 6        # say it once, then once every 6h — never nag


def watchdog():
    """Tell the user when the agent has gone quiet.

    On 22 Aug 2026 serve stopped answering and kept running: the process was
    up, systemd said active, and nothing surfaced it for 28 hours. Silence
    that looks like health is the worst failure this system can have, because
    the whole point is that you stop checking. So: a separate process, on a
    timer, that talks to Telegram directly and does not share a single line
    of the failing path.
    """
    now = dt.datetime.now(dt.timezone.utc)
    beat = store.kv_get("heartbeat")
    if beat:
        age_min = (now - dt.datetime.fromisoformat(beat)).total_seconds() / 60
        if age_min < WATCHDOG_STALE_MIN:
            store.kv_set("watchdog_alerted", None)   # recovered; re-arm
            return
        detail = f"no telegram poll in {int(age_min)} min"
    else:
        detail = "never checked in since last restart"

    last = store.kv_get("watchdog_alerted")
    if last and (now - dt.datetime.fromisoformat(last)).total_seconds() < \
            WATCHDOG_REMIND_H * 3600:
        return                                        # already said it

    for chat_id in config.ALLOWLIST:
        try:
            tg.send(chat_id, f"heads up — my main loop is stuck ({detail}). "
                             f"capture still works: /c <thing>. "
                             f"logs: journalctl -u idioteque -n 50")
        except Exception:
            traceback.print_exc()
    store.kv_set("watchdog_alerted", now.isoformat())
    print(f"watchdog: alerted — {detail}", flush=True)


def selftest():
    from . import events, rank
    print("ledger:", config.LEDGER, "exists:", config.LEDGER.exists())
    print("events:", len(events.read()))
    print("commitments:", rank.commit_count())
    print("brief renders:", len(brief.render_brief()), "chars")
    print("now renders:", len(brief.render_now()), "chars")
    print("OK")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    {"serve": serve, "brief": brief.morning_push,
     "alarms": brief.alarm_tick, "selftest": selftest,
     "sync": connectors.sync, "ics": connectors.ics_pull,
     "whoop": connectors.whoop_pull, "watchdog": watchdog,
     "gcal": connectors.gcal_pull,
     "mail": mail, "web": connectors.state_push,
     "outbox": connectors.outbox_drain}[cmd]()
