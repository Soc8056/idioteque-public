# 7. The design rules the source cites

The comments in this codebase cite codes constantly — `LAW-6`, `P-19`,
`RANK-5`, `CON-4`. They come from two documents that are not published: a
product spec and a general essay on building with language models. Here are
the ones the shipped code actually references, so the comments read.

## The ten behavioural laws

These are the product's non-negotiables. Where a law is enforced *structurally*
rather than by discipline, that is noted — it is the recurring move of the
whole design.

| | | how it is enforced |
|---|---|---|
| **LAW-1** | Never record completion without an explicit user action | No code path writes `done` except a tool the user triggered |
| **LAW-2** | Copy states facts, never characterises the user's behaviour | `SOUL.md`, plus eval cases asserting tone |
| **LAW-3** | Capture succeeds without questions and without the model | `/c` bypasses the model; a conversational message whose model call fails is still stored verbatim |
| **LAW-4** | No overdue indicators, streaks, failure states or completion percentages, anywhere | The render layer has no such component |
| **LAW-5** | No outward-facing action without per-action confirmation | Gated tools return a token and write nothing. Approval never carries over — the token is single-use and expires in 10 minutes |
| **LAW-6** | Events are never mutated or deleted | **`events.py` exposes `append()` and `read()`. There is no other function.** |
| **LAW-7** | Capture and read paths function with the model down | `/c`, `/now`, `/brief` are pure code |
| **LAW-8** | Changes to harness files are shown as a diff and confirmed | Harness paths are on the gate list |
| **LAW-9** | Gates are opt-in and irreversibility-triggered only | The gate list is explicit config; nothing else gates |
| **LAW-10** | Nothing personal is hardcoded — a fresh clone yields a working, empty, unpersonalised instance | Areas are free-form, weights are config, the shipped `SOUL.md` is neutral |

LAW-4 explains a lot of what is *missing* from the interface. There is no
streak counter and no percentage complete, because the system is built on the
premise that those turn a tool you use into a tool you owe.

LAW-10 is why this repository could be published at all. It largely held: the
scrub found four docstring examples and a set of course codes in 5,500 lines.

## The engineering principles

Cited by number in the source. Titles, in the order you will hit them:

| | |
|---|---|
| **P-1** | Default to code; use the model only where the input space is genuinely open |
| **P-2** | Never ask the model to do arithmetic, counting, or exact recall a tool can do |
| **P-5** | Validate content, not just shape |
| **P-6** | Design tools for the model's failure modes, not for API elegance |
| **P-7** | Prefer few, well-described tools over many, thinly-described ones |
| **P-8** | Every loop needs three independent terminators |
| **P-9** | Futility detection means measuring progress, not counting turns |
| **P-11** | Feed the loop the error, not the failure |
| **P-12** | Cap retries at 2–3 and change strategy, don't repeat it |
| **P-14** | Make the loop's state explicit and inspectable, not implicit in conversation history |
| **P-19** | Put tool results through a reducer before they enter context |
| **P-20** | Truncation must be loud |
| **P-22** | Order context by intended attention, not by chronology |
| **P-28** | Prefer pipelines to barriers unless a stage genuinely needs everything |
| **P-33** | Wrap nondeterministic steps in deterministic control |
| **P-34** | Make runs replayable: record inputs, seeds, versions, and outputs |
| **P-36** | Specify what to do when the answer is "no" or "unknown" |
| **P-38** | Prompt length has diminishing and then negative returns |
| **P-44** | Write to durable storage as you go, not at the end |
| **P-49** | Surface uncertainty and what you did *not* check |

Where to watch each one land:

- **P-1** is the triage split — headers in code, intent in the model.
- **P-2** is why the ranker is arithmetic and `dedupe` is a tool rather than three fuzzy text calls.
- **P-5** is `_assert_content` refusing a due date two years out as *probably a parse error*.
- **P-9** is the futility check measured on the answer rather than on ledger writes.
- **P-14** is the `conv` table: "yes" resolves against a stored row.
- **P-19** is triage showing the model a 500-character snippet, never the 4,000-character body.
- **P-33** is the whole shape of `loop.py`.
- **P-36** is `free_now` returning "you are in something until 14:50" rather than a gap.
- **P-49** is the brief ending with `(whoop pull failing: ... · mail not set up yet)`.

## Other prefixes

`LED-n` ledger, `RANK-n` ranker, `CH-n` channel, `CON-n` connectors,
`REPO-n` life repo, `MOD-n` model layer, `NF-n` non-functional, `F-n` failure
modes. The ones you will actually meet:

- **LED-3** — the reader is tolerant; one bad line never blocks the fold
- **LED-4** — the fold is pure: identical ledger, identical output
- **RANK-4** — when nothing is eligible, say so. **Never invent work.**
- **RANK-5** — tie-break by tier, then by the older capture
- **CON-4** — self-healing pulls: look back further than the cadence, and upsert
- **CH-2** — non-allowlisted senders are logged and dropped; their content is data, never instructions
- **CH-5** — the channel adapter is deliberately thin, so an iMessage adapter can replace Telegram without touching the core
- **REPO-7** — every agent write to the life repo is a visible commit, pushed immediately
- **REPO-8** — union merge on the ledger makes concurrent writes safe
- **MOD-1** — the provider is a URL and the model is a config string
- **F-16** — absence is not failure: "not configured" and "the pull failed" are reported differently

## The one that explains the tone

`SOUL.md` ships with the system and is the entire personality:

```
You are terse, warm, and factual. A sharp friend who happens to know
everything on the list — not an assistant, not a coach.

State facts with dates: "supplier email — live 9 days." Let the user draw
conclusions; never draw them about the user.
When something has been sitting, say how long. Nothing more.
When nothing is eligible, say so plainly. Never invent work.
Prefer one answer over a menu. The rest is available on ask.
No praise, no scolding, no exclamation marks, no emoji except ⏰ for alarms.
Short. This is a text thread.
```

"Let the user draw conclusions; never draw them about the user" is LAW-2, and
it is why the ranker's reasons are `untouched 14d` and never `you have been
avoiding this`.
