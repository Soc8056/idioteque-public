# Idioteque — public edition

A personal agent that lives on a $5 VPS, is reached over Telegram, and keeps
everything it knows in an append-only text file.

This repository is a **sanitised copy** of a system that is actually running.
It is here so the design can be read end to end by someone who is not its
owner. Every module, every systemd unit and every line of the web surface is
real code from the live system. What has been removed is one person's data —
their inbox, their calendar, their food, their classes. See
[REDACTIONS.md](REDACTIONS.md) for the exact list.

About 5,500 lines of Python in the agent, 1,900 more in tests, and 1,400 of
vanilla JavaScript in the page. **No dependencies.** Not "few" — none. The standard library talks HTTP, parses
iCal, speaks IMAP and writes SQLite, and every one of those is used directly.

---

## The one-paragraph version

You text it. It writes what you said to `ledger.jsonl` as one JSON line and
never edits that line again. Everything you can see — your list, your week,
your inbox, your calendar — is computed by replaying that file from the top.
Connectors on systemd timers pull coursework, mail, calendar and wearable data
in. A ranker decides, in plain arithmetic, what you should do next. Anything
that leaves the machine — a calendar write, an email draft — stops and asks
you first, and the thing you approve is the literal diff, not the model's
summary of it.

## What runs where

```mermaid
flowchart TB
    subgraph phone["your phone"]
        TG["Telegram"]
        WEB["the web page<br/>(Vercel, static)"]
    end

    subgraph vps["the VPS — one small box, the only writer"]
        SERVE["idioteque.service<br/>long-poll loop"]
        TIMERS["10 systemd timers<br/>brief · alarms · mail · gcal<br/>ics · whoop · sync · web<br/>outbox · watchdog"]
        LEDGER[("ledger.jsonl<br/>append-only")]
        SQLITE[("SQLite<br/>derived, rebuildable")]
    end

    subgraph out["outside"]
        MODEL["OpenRouter"]
        GOOG["Gmail IMAP<br/>Google Calendar"]
        MOODLE["Moodle .ics"]
        WHOOP["WHOOP API"]
        REDIS["Upstash Redis<br/>two keys + a queue"]
        BACKUP["off-site git remote"]
    end

    TG <-->|"long poll, no open ports"| SERVE
    SERVE --> LEDGER
    TIMERS --> LEDGER
    LEDGER --> SQLITE
    SERVE <--> MODEL
    TIMERS <--> GOOG
    TIMERS <--> MOODLE
    TIMERS <--> WHOOP
    TIMERS -->|"rendered JSON only"| REDIS
    TIMERS -->|"git push"| BACKUP
    WEB -->|"read"| REDIS
    WEB -->|"intents, never writes"| REDIS
    REDIS -->|"drained every 30s"| TIMERS
```

The important thing that diagram encodes: **the page cannot write.** It drops
an intent in a Redis queue and the server decides what that intent means.
That is why `web/api/` is thirty lines of validation and an `LPUSH` rather
than an application.

## Read it in this order

| | |
|---|---|
| [docs/01-architecture.md](docs/01-architecture.md) | The three machines, what each one is allowed to do, and why the ledger has exactly one writer |
| [docs/02-ledger.md](docs/02-ledger.md) | The event model. Every kind, the fold, and why there is no `delete()` to call |
| [docs/03-the-loop.md](docs/03-the-loop.md) | One message in, one reply out: bypass commands, the bounded tool loop, and the approval gate |
| [docs/04-connectors.md](docs/04-connectors.md) | Mail, calendar, coursework, wearable — pull cadence, and the mail triage split between code and judgement |
| [docs/05-web-surface.md](docs/05-web-surface.md) | `today.json`, the outbox pattern, and why a deployment-per-minute went away |
| [docs/06-deploy.md](docs/06-deploy.md) | Every systemd unit, what it runs and how often; the whole setup script |
| [docs/07-design-rules.md](docs/07-design-rules.md) | The `LAW-n` and `P-n` codes the source comments cite constantly |

## The map of the source

```
idioteque/
  main.py        entry points — one per systemd unit
  loop.py        the message loop: bypass → model+tools → validate → reply
  events.py      the ledger. append() and read(). Nothing else exists.
  project.py     the fold: ledger → the current picture
  rank.py        what to do next, in arithmetic
  brief.py       /now, /brief, the morning push, alarms, pre-alerts
  skills.py      the 14 tools the model is given
  model.py       OpenAI-compatible client with a provider fallback chain
  store.py       SQLite: conversation state, run log, poll offset
  tg.py          Telegram adapter — receive() and send(), deliberately thin
  connectors.py  every pull, plus the git sync and the Redis outbox drain
  mail.py        IMAP. Reads, and drafts. Contains no way to send.
  triage.py      which mail is a person asking you for something
  gcal.py        Google Calendar, scoped so writes cannot reach your real one
  body.py        food, training, the scale
  publish.py     builds today.json — the contract with the page
  config.py      every tunable, in one file

deploy/          systemd units, setup.sh, and the blank life-repo template
web/             the Vercel side: 6 API routes and one 1,400-line page
tests/           237 tests, stdlib unittest, no fixtures directory
evals/           8 cases that assert which tools get called, and which do not
tools/           one-off OAuth and diagnostic scripts
```

## Three things worth stealing even if you never run this

**The ledger has no `delete()`.** `events.py` exposes `append()` and `read()`.
A correction is a new event on top of the old one. "Nothing is ever lost" is
not a promise the code makes in a comment — it is a function that does not
exist. The same move appears twice more: `mail.py` never imports `smtplib`,
so "draft, never send" is structural; and the mail-triage model call passes
`tools=None`, so a tool call is not a thing that can come back from reading a
stranger's email.

**You approve the diff, not the summary.** When the agent proposes a calendar
event, the string you are shown is built in code and concatenated verbatim
into the reply. It cannot be paraphrased, because a model once rendered
`!! REPEATS EVERY DAY` as "(repeats daily)" mid-sentence and the yes was
honest.

**Three outcomes, never two.** Asked whether you are free at a time, the
calendar answers FREE, BUSY, or *I cannot see that far*. The third one is
never collapsed into the first. Most of the hard-won code in here is some
version of that distinction.

## Running it

```bash
python3 -m pytest tests/ -q
```

No install step. See [docs/06-deploy.md](docs/06-deploy.md) for the server.

## Licence

MIT. It is one person's tool, published to be read rather than adopted — but
if a piece of it is useful, take it.
