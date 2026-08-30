# 3. The loop

One message in, one reply out. `loop.py`, 278 lines.

The shape is deterministic-pre, one bounded model call with tools,
validation, then effects. The model is wrapped in code on both sides; it is
never the outermost thing.

## Before the model

Three checks run in pure code, in order, and any of them can end the turn.

**1. Bypass commands.** `/c <text>`, `/i <text>`, `/now [minutes]`, `/brief`
and `/start` never touch the model. This is what makes "capture works when
the model is down" true rather than aspirational.

**2. A pending approval.** If there is an outstanding gate and your message is
in the yes-list or the no-list, it resolves in code against a stored row.
Never against the model's reading of the transcript. The lists are
deliberately short — anything ambiguous falls through and gets asked again
rather than guessed:

```python
_YES = {"y", "yes", "yeah", "yep", "yup", "ya", "ok", "okay", "k", "sure",
        "do it", "go", "go ahead", "send it", "confirm", ...}
```

**3. Otherwise** the conversational path opens: system prompt, twenty messages
of history, and fourteen tool definitions.

## The bounded loop

At most eight rounds of tool calls. Three independent terminators, none of
which is a turn counter alone:

**Round cap.** Eight. On exhaustion it does not say "try again more
directly" — it names what it actually attempted, so you have something to act
on:

> that took more steps than I allow myself and I stopped rather than keep
> going. I got as far as: capture, close. Nothing was written that shouldn't
> have been.

**Futility, measured on the answer.** If the same call returns a
byte-identical result twice, asking a third time cannot tell us anything new.
This deliberately replaced an earlier check that counted ledger writes — a
proposal tool writes nothing by design, so two legitimate `schedule()` calls
always looked like a loop and the turn was killed.

**A destructive budget.** At most three `done`/`drop` events per exchange.
This exists because the agent, stuck in a loop it could not win, once dropped
both copies of a real task and then dropped its own replacement. Nothing was
lost from the ledger — but the list was wrong and nobody would have known.

## After the model

Every number of two or more digits in the reply must appear in the evidence,
where evidence is the tool results plus your own message:

```python
def _numeric_claims_ok(reply, evidence):
    nums = set(re.findall(r"\d{2,}", reply))
    return all(n in evidence for n in nums)
```

Fail, and it gets **one strategy-changing retry** — not the same call again,
but an explicit instruction to restate using only numbers that appear in the
results. Fail again and the reply is replaced with the deterministic
`/now` template. A templated answer beats a confident wrong number.

## The gate

Anything that leaves the machine stops and asks. There are four gated
actions: create an event, create a recurring event, delete an event, save an
email draft.

A gated tool **writes nothing**. It returns `{"gate": token,
"wrote_nothing": true, "diff": "...", "confirm": "..."}`, and the token is
stored as an explicit row with a ten-minute expiry.

The critical part is what you are shown:

```python
lines = []
if p.get("repeat"):
    lines.append(f"!! REPEATS {_FOREVER[p['repeat']]} — not just once")
lines.append(f"+ {p['title']} — {when}–{end}")
lines.extend(_conflict_lines(p["start"], duration))
```

That string is built in code and concatenated into the reply **verbatim**.
`loop.py` does not let the model paraphrase it, because on 25 August the model
rendered `!! REPEATS EVERY DAY` as "(repeats daily)" mid-sentence, on an event
the user had just said must not recur, and the yes was honest.

> What you are approving is not the model's summary of the change; it is the
> change.

The conflict lines have three outcomes and never two:

```
   Thu 4 Sep 2:00pm — nothing else on your calendar
!! CLASHES — Thu 4 Sep 2:00pm
     with BIO-101 (Thu 4 Sep 1:30pm)
?? NOT CHECKED — Thu 4 Dec 2:00pm: that's past 12 Sep, which is as far as my calendar copy goes
```

Collapsing the third into the first is the exact failure the function exists
to prevent.

## The tools

Fourteen, one per intent, and the model selects them — you never name them.
The interesting ones are the ones that exist because of a specific failure:

| tool | why it exists in this shape |
|---|---|
| `schedule` / `schedule_repeating` | Two tools, not one with a `repeat` parameter. Told repeatedly not to recur, the model set daily anyway. **An optional field it can fill in wrongly is a field it will fill in wrongly** — so recurrence now requires deliberately reaching for a differently-named tool. |
| `skip` | "Not this" used to call `drop`, which deleted the thing. It means "give me something else". |
| `dedupe` | Arithmetic, so it belongs in code. Asking the model to do it through three fuzzy text calls burned eight rounds and got nowhere. |
| `close` with handles | Two live items with identical bodies could not be separated by any sentence, so "retry with more words" was advice the caller could not take. Handles make ambiguity actionable. |
| `unschedule` | The model once reached for `close()` and then narrated a calendar deletion that never happened. **A missing capability became a false claim**, which is worse than a refusal. |
| `mail_draft` | No `to` parameter, structurally. It can answer something in your inbox and cannot originate mail to an address of the model's choosing. |

Items carry a six-character handle — the tail of a UUIDv7, which is random.
Every tool that returns items returns handles, and every tool that acts on
items accepts them.

## Conversation state

Explicit, in SQLite, not implicit in the transcript:

```sql
CREATE TABLE conv (
  chat_id INTEGER PRIMARY KEY,
  recent_refs TEXT DEFAULT '[]',
  pending_gate TEXT,               -- json {token, action, expires} | null
  miss_streak INTEGER DEFAULT 0
);
```

"Yes" resolves against `pending_gate` or it means nothing.

Every model call is also written to a `runlog` table with the model, a hash of
the prompt, the tools called, the output and the token counts — so any run can
be replayed.
