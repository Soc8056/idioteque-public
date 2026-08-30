# 2. The ledger

One file. One JSON object per line. Appended to, never edited.

```json
{"id":"01924f8e-...","ts":"2026-08-24T14:02:11-04:00","kind":"capture","source":"tg:4417","payload":{"body":"email the advisor about registration","due":"2026-08-29"}}
```

`id` is a UUIDv7, so the file is sorted by time simply by being written in
order. `source` records where it came from — `tg:<message_id>`, `ics:<uid>`,
`web`, `mail:<handle>`, `scheduler`. Every item in the system can be traced
back to the thing that created it.

## There is no delete

`events.py` exports exactly two functions that touch the file: `append()` and
`read()`. There is no `update()`, no `delete()`, no `edit()`.

This is the design's load-bearing structural choice and it recurs everywhere:

- `mail.py` never imports `smtplib`, so "draft, never send" is not a rule the model is asked to follow
- `triage.py` calls the model with `tools=None`, so a tool call is not something that can come back from reading a stranger's email
- `t_mail_draft` has no `to` parameter and never will; the recipient is read off the `From` header in code

The pattern: **make the wrong thing impossible rather than forbidden.** A law
in a prompt is a request. A law in the shape of the code is a law.

## The kinds

Twenty-four, and the list is closed — `_assert_content` rejects anything not
in it, by name, with the valid set in the error.

| group | kinds | what they mean |
|---|---|---|
| capture | `capture` `idea` | something you are on the hook for / something you are not |
| lifecycle | `touch` `done` `drop` `park` `reopen` `undo` | what became of it |
| correction | `clarify` `correction` | a field was wrong; the original stays |
| alarms | `alarm.set` `alarm.fired` `alarm.cancel` | a text at a moment |
| signal | `ranking.miss` `cap.noted` `conflict.detected` `conflict.resolved` | what the system noticed |
| record | `decision.logged` `connector.pull` `session.start` `session.end` | provenance |
| body | `ate` `lifted` `weighed` | what was eaten, what was lifted, what the scale said |

Two of those repay attention.

**`ranking.miss`** is written when you say "not this" about the top
recommendation. It does not close anything. It is the single most valuable
signal the system collects, on the theory that nobody can specify their
priorities upfront but anyone can recognise a wrong answer in one second. The
item sinks for the rest of the day and comes back tomorrow, because a skip is
"not now", not "never".

**`undo`** means "this never happened", everywhere, uniformly. A mis-tapped
meal reuses it rather than inventing a delete that the append-only law would
then have to make an exception for.

## Assertions on the write path

`_assert_content` runs before anything is written, and checks content rather
than shape:

- a `capture` whose body is `""`, `todo`, `tbd`, `xxx` or `...` is refused
- a `due` more than a year past or two years out is refused as *probably a parse error*
- an `alarm.set` in the past is refused
- a `ref` that does not resolve to a known event id is refused

Every message is specific and actionable, because it is going to be read by a
model that has to decide what to do next: not `invalid input` but
`due 2019-03-04 is more than a year past; probably a parse error`.

## The fold

`project.fold()` replays the file from the top and returns the current
picture. It is pure: same ledger, same output, always. Nothing derived is ever
stored as truth — the SQLite database holds conversation state and a run log,
and could be deleted at any time without losing anything.

```mermaid
flowchart LR
    A["ledger.jsonl"] --> B["fold()"]
    B --> C["live items"]
    B --> D["pending alarms"]
    C --> E["rank()"]
    E --> F["/now · /brief · today.json"]
    C --> G["all_items()<br/>including closed"]
    G --> H["the semester view"]
```

Reading is deliberately tolerant: a line that will not parse is skipped, and
one bad line never blocks the fold. The alternative — refusing to start
because byte 40,000 is corrupt — is a system that fails closed on the one file
you cannot afford to lose access to.

## Two projections, two questions

`fold()` answers *what is live*. `all_items()` answers *what ever existed and
what became of it*, which is the right question for a semester view where most
of the list is things you already handed in.

They were the same function until a correction to a closed item started
getting dropped on the floor — re-filing something already turned in left the
record showing the old class forever. `all_items()` now applies `clarify`
patches to closed items too.

## Deduplication is arithmetic

`project.near_duplicate()` is code, not a model call, and it is worth reading
for one detail:

```python
# Numbers are the whole meaning. "read chapter 3" and "read chapter 4"
# score 0.93 on string similarity and are completely different pieces
# of work; so does "problem set 2" against "problem set 3". If the
# digits differ at all, these are not the same thing.
if nums != re.findall(r"\d+", o_norm):
    continue
```

Capture is *never* blocked by this — the law is that capture never asks and
never fails. The check exists so the reply can *mention* it, which is what
stops a duplicate surviving unnoticed for a week.
