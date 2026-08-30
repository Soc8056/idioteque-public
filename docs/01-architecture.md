# 1. Architecture — what runs where

Three machines, and each one is allowed to do exactly one kind of thing.

## The box

A single small VPS running Ubuntu 24.04. It holds the ledger, runs the
Telegram loop, and is **the only writer of anything that matters**. Every
other surface in the system proposes; this one decides.

It has no inbound ports open except SSH. `setup.sh` sets `ufw default deny
incoming` and the Telegram connection is a long poll — the box dials out and
holds the connection for 50 seconds at a time, so there is no webhook and
nothing to expose.

Two things live on it:

- `/home/idio/life` — a **git repository**, and the actual product. The ledger, the harness files, the initiatives, the rendered state. It syncs every ten minutes to a bare repo on the same box and then to an off-site remote.
- `~/.idioteque/` — SQLite, OAuth tokens, and the mail cache. Deliberately *not* in the life repo: the life repo pushes off-site, and a rolling fortnight of full email bodies must not.

That second distinction is load-bearing and stated in the source
(`connectors.py`, `MAIL_CACHE`). `calendar.json` can live with being backed
up. Your inbox cannot.

## The page

A static HTML file on Vercel. One file, ~1,400 lines of vanilla JS, no build
step and no framework. It reads two JSON blobs and renders nine tabs.

It has no database and no server logic. The six routes in `web/api/` exist
only to validate a shape and push it onto a queue.

## The queue

Upstash Redis, used for three things and nothing else:

- `idioteque:today` — the rendered state, `SET` with a 900-second TTL
- `idioteque:calendar` — same
- `idioteque:outbox` — a list the page `LPUSH`es intents onto

The TTL matters: a stale key **expires rather than lying quietly**. A page
showing nothing is a page you know is broken. A page showing yesterday is not.

## Why the page cannot write

This is the central constraint, and everything about `web/api/` follows from
it.

> There is exactly one writer of the ledger, and it is the server. The page
> is a rendering. It cannot write; it drops an intent in a queue and the
> server decides what that intent means.

So `api/did.js` does not close a task. It validates that it received something
shaped like a checkbox tick and pushes `{"kind":"did","action":"done","id":"a3f19c"}`
onto a list. Thirty seconds later `outbox_drain()` pops it, resolves the
handle against the current fold, and appends a `done` event — or refuses,
because the handle no longer resolves.

The security property this buys is stated in `connectors.py`: the worst thing
someone holding the Upstash token can do is cause the bot to send its owner a
draft they then decline. **No approval token is ever published to Redis**,
because the token that authorises reading `today.json` is the same token that
authorises writing to the queue. Putting an approval there would collapse the
gate into the transport.

## The path a message takes

```mermaid
sequenceDiagram
    participant U as you
    participant T as Telegram
    participant L as loop.py
    participant S as skills.py
    participant E as ledger
    participant M as OpenRouter

    U->>T: "email the advisor about registration"
    T->>L: long poll returns
    Note over L: allowlist check — a non-allowlisted<br/>sender is logged and dropped
    L->>L: bypass command? no
    L->>L: pending approval? no
    L->>M: system prompt + 20 msgs of history + 14 tools
    M-->>L: tool_call: capture(body=...)
    L->>S: execute
    S->>E: append("capture", ...)
    S-->>L: {ok, id, possible_duplicate}
    L->>M: tool result
    M-->>L: "ok — heads up, you already have..."
    Note over L: every number ≥2 digits in the reply<br/>must appear in the evidence
    L->>T: reply
    L->>E: publish.write() — the page is current
```

## The degradation ladder

The system is designed around the model being unavailable, because at one
point it was, repeatedly — free-tier daily caps are a normal failure here,
not an exception.

| The model is | What still works |
|---|---|
| fine | everything |
| rate-limited on the primary | `model.chat()` backs off 20s, retries once, then falls through a configured chain of alternates *from different providers* |
| entirely unreachable | `/c`, `/now` and `/brief` run pure code and never touch it. A conversational message is **still captured verbatim** and the reply says so honestly. Alarms fire. Connectors pull. The page renders. |
| fine, but the whole loop has hung | a separate process on a 5-minute timer, sharing no code with the failing path, texts you that the loop is stuck |

That last one exists because on 22 August the service stopped answering and
kept running — the process was up, systemd said `active`, and nothing
surfaced it for 28 hours. **Silence that looks like health is the worst
failure this system can have**, because the entire point is that you stop
checking.

## Stack, and what is deliberately absent

Python 3 standard library. SQLite. git. systemd. That is the list.

No framework, no ORM, no `requests`, no agent library, no vector store, no
Docker. `urllib` speaks to five different HTTP APIs, `imaplib` speaks IMAP,
and the iCal parser is forty lines because Moodle's export is simple enough
that a dependency would be the more complicated choice.
