# 5. The web surface

One static HTML file, six API routes that do almost nothing, and a Redis
queue between them and the box.

## today.json is the contract

`publish.py` renders it on every message and once a minute, atomically (write
to `.tmp`, then `replace` — the page must never read a half-written file). It
is never more than a minute behind the ledger.

```
generated  date
top              the one recommendation, with its score and reasons
commitments      everything live and ranked, each with a handle
coming_up        dated beyond the horizon: logged, not live
school           every class, every assignment, done and not
ideas            parked
closed_today
cap              {live, max}
alarms
gaps             free stretches between now and 22:00
free_now         are you free RIGHT NOW, or in something until when
calendar_today
body             recovery, sleep, strain
health           food · training · weight · readiness
mail             the triaged inbox, flagged untrusted
connectors       nine status rows: ok, note, timestamp
```

Everything the page needs to show, and every handle it needs to send a
check-off back with, is in there. The page has no other source of truth.

### `gaps` versus `free_now`

Two functions that look like one and are not.

`gaps()` answers *when are the windows today*. `free_now()` answers *are you
free right now*:

> Reading the first gap as "you have 25 minutes" while you are sitting in a
> lecture until 14:50 is worse than saying nothing, because it is confidently
> wrong about the only thing being asked.

There is a third, `windows()`, for times to **offer someone else**. It starts
at a civilised hour rather than at `now`, and it will not offer anything past
what the calendar cache can see — *an unknown slot must never be presented to
a professor as an available one.*

### The untrusted region

`mail` is the only region of `today.json` written by a stranger. It is flagged
`"untrusted": true, "render": "text"`, every string in it has already been
stripped of control characters and length-capped in code before it got there,
and the renderer uses `textContent`, never `innerHTML`.

## The outbox

```mermaid
sequenceDiagram
    participant P as the page
    participant A as api/did.js
    participant R as Upstash
    participant D as outbox_drain
    participant L as ledger

    P->>P: tick the box — UI updates instantly
    P->>A: POST {action:"done", id:"a3f19c"}
    A->>A: validate shape only
    A->>R: LPUSH idioteque:outbox
    A-->>P: 200
    Note over D: ...up to 30s later
    D->>R: RPOP (up to 50)
    D->>D: _apply() — resolve the handle<br/>against the current fold
    alt handle resolves
        D->>L: append("done", "web", ref=uid)
    else stale or unknown shape
        D->>D: refuse and count it
    end
    D->>R: SET idioteque:today (fresh render)
```

`_apply()` is where authority lives. It refuses unknown shapes rather than
guessing, and it validates against reality rather than against a schema:

```python
if not 0 < kcal <= 5000:
    return f"skipped: {kcal} calories in one sitting is a typo"
if not 80 <= lb <= 400:
    return f"skipped: {lb} lb is not a person"
```

The page tick updates the UI immediately, and if the network is down the
intent is queued in the browser and sent later. The optimistic update is safe
precisely because the page is not the writer — worst case, the box refuses and
the next render puts the box back.

## Why state stopped living in the repo

Originally the server committed `today.json` to the repo Vercel watches.

> That works exactly once and then bankrupts you: the state regenerates every
> minute, so every push is a new deployment, and Vercel's free tier allows a
> hundred a day against roughly seven hundred needed.

The queue already running for writes serves reads just as well, and it is
better on every axis — no git latency, no deploy churn, and the repo now
changes only when the *code* does.

## Drafting an email, across three surfaces

The most interesting path in the system, because the authority stays put while
the interaction moves.

1. On the **page**, you type what you want to say and hit send. That is an ask.
2. `api/mail.js` pushes `{"kind":"mail_draft_request","h":"m4c9e1b","say":"..."}`.
3. `outbox_drain` picks it up and calls `t_mail_draft`, which asks the model for a reply body — with `tools=None`, reading the other person's email as quoted data.
4. The result is a **gate**, and the diff is sent to you **on Telegram**.
5. You reply `yes` in the allowlisted chat. `commit_gate` runs the IMAP `APPEND`. It lands in Drafts. Nothing is sent.

> The queue carries no authority. A gate token is never published to Upstash,
> because the token that authorises reading `today.json` is the same token
> that authorises writing to this queue — putting an approval there would
> collapse the gate into the transport. So the page can only ASK, and the yes
> still happens on the box, in the allowlisted chat.

The draft diff shows the literal reply text, plus a conflict check against
every specific time it proposes.

## The page itself

`web/index.html` — nine tabs, no build step, no framework, no dependencies.
State is one object; a change re-renders the screen.

The split it draws everywhere: **protocol lives on the page, state comes down
in `today.json`.** Your training programme is a constant in the file, so the
tab reads correctly when the box is quiet. What you actually lifted travels
through the queue like every other write.

The `skincare` tab is the extreme version — fully static, reads no state,
writes nothing, and is therefore the one tab that is completely correct while
the server is down. *(Its contents are redacted here; see
[REDACTIONS.md](../REDACTIONS.md).)*
