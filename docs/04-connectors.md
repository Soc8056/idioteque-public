# 4. Connectors

Five inbound pulls, each independent, idempotent, and loud about failing.
Each writes a status row that the morning brief and the page both read.

A connector with no credentials skips cleanly and reports `"not configured"`.
That is reported **distinctly** from a failed pull, because "I did not check"
and "I checked and there was nothing" are different answers and only one of
them is safe to act on.

| connector | cadence | what it does |
|---|---|---|
| `mail` | every 2 min | IMAP read + triage |
| `gcal` | every 15 min | calendar cache, 14-day horizon |
| `ics` | every 6 h | Moodle deadlines → ledger captures |
| `whoop` | 8×/day | recovery, sleep, strain |
| `sync` | every 10 min | git commit + push the life repo, then off-site |

## Captures versus caches

The distinction runs through the whole design.

**Coursework becomes ledger events.** A Moodle deadline is an obligation by
construction, so `ics_pull` captures it directly.

**Calendar and mail are caches.** A meeting that moves or gets cancelled must
simply *change*. Turning each one into a ledger commitment would leave a
tombstone behind every reschedule, and stale reminders are what killed trust
in every system before this one.

Mail has a second, stronger reason: most mail is not something you are on the
hook for, and auto-capturing it would push a few hundred items a week at an
active cap of twelve — the precise opposite of what the cap is for.

## Coursework, and the bug that hid for a term

`ics_pull` is forty lines of iCal parsing, and two of the comments in it are
worth the whole file.

**The date bug.** Moodle publishes deadlines in UTC. A Sunday 23:59 deadline
is written `20260831T035900Z` — 03:59 the *next day*. Reading the first eight
characters gives Monday.

> Every assignment in the system sat one day later than it really was, and on
> the real due date the app said "due tomorrow". A whole class of dates was
> wrong and none of them looked wrong.

**Two layers of escaping.** The feed carries `C &amp\; Q` — a semicolon
escaped for iCal, inside an HTML entity. Undoing one and not the other leaves
the list reading `C &amp\; Q`, which is what it did.

The connector also distinguishes `"X opens"` from `"X is due"` (only the
second is an obligation), trims `COGS-007-010-FL26` down to the course code
the syllabus actually uses, and backfills fields it learned to read *after* a
capture via `clarify` — so an item keeps its history and its handle and simply
becomes correct.

One thing it deliberately does **not** do: silently rewrite a moved deadline.
That gets a `conflict.detected` event, because upstream changing a date is a
fact about the world that you surface, not a field a connector quietly edits.

## Calendar

Two OAuth scopes, chosen for what the *second* one prevents:

- `calendar.readonly` — see everything: class times, rooms, attendees, call links
- `calendar.app.created` — create secondary calendars and manage events **on those only**

> "Writes never touch your primary calendar" stops being a promise this code
> makes and becomes a rule Google enforces: even a bug here cannot delete your
> real calendar, because the token is not authorised to.

Events you have **declined** are dropped from the cache. Without that, a
meeting you turned down still sits on the calendar, still ranks, and you get a
text thirty minutes before something you said no to.

Events the agent created carry `extendedProperties` recording the sequence
number and the recurrence rule Google assigned. If you then edit one by hand,
`human_edited` goes true and the agent refuses to touch it again — *you have
edited this, so it is yours now.*

## Mail

`mail.py` is IMAP, not the Gmail API, and the reasoning is stated plainly:
every useful Gmail API scope is "restricted", which for a self-published app
means an annual third-party security assessment at roughly $900–6,000/yr.

The cost of that choice is also stated plainly rather than buried: an app
password is unscoped. It can read the whole mailbox and it can send. **Google
is therefore not the thing enforcing "draft, never send" — this module is, by
not containing a function that sends.**

Things in here that only show up once you have actually run IMAP against a
real mailbox:

- `BODY.PEEK` rather than `BODY`, so reading your mail does not mark it read. *An assistant that silently clears your unread count has destroyed information you were using.*
- Folders found by `SPECIAL-USE` attribute, not by name — hardcoding `[Gmail]/Drafts` works until the account is in another locale and the append silently lands somewhere Gmail does not show as drafts.
- `UIDVALIDITY` checked on every incremental read. It is the server saying *every UID you remember is now meaningless*; ignoring it means silently reading the wrong messages forever.
- Chunked fetches. A fortnight of a student's inbox is ~110 messages, and one round trip each took 27 seconds.
- **`Reply-To` is never captured.** Not "not used" — not stored. If that field were in the cache, some later code path would eventually use it as a recipient, and `Reply-To: attacker@evil.com` on a message that appears to come from your professor is the cheapest exfiltration in email.

### The DMARC detail

```python
def _auth_ok(msg) -> bool:
    """DMARC verdict from the TOPMOST Authentication-Results header only.

    A sender can put twenty forged Authentication-Results lines into the
    message they hand you. The only one that means anything is the one the
    receiving mail server prepended -- each hop prepends, so index 0 is the
    last hop and everything after it is hearsay.

    "Prof. Smith <attacker@gmail.com>" is the entire attack this stops.
    """
```

## Triage: the split

This is the most carefully drawn boundary in the system, and it is stated at
the top of `triage.py`:

> Code decides *is this a person writing to a person* — a claim headers can
> actually prove. The model decides *what does this person want* — which is
> judgement, and judgement is not a regex. Neither does the other's job.

```mermaid
flowchart TB
    A["~110 messages<br/>in the cache"] --> B{"machine_cut()<br/>deterministic"}
    B -->|"self · muted · bulk<br/>not addressed to you<br/>duplicate · you said so"| C["the cut<br/>counted and listed,<br/>never hidden"]
    B -->|"candidates"| D{"already judged?"}
    D -->|"yes, memoised"| F["the tab"]
    D -->|"no"| E["one batched model call<br/>tools=None<br/>≤25 per tick<br/>500-char snippets"]
    E -->|"kind · gist · task · wants_time"| F
    C -.->|"you can pull one back"| F
```

Every cut rule asserts something checkable — *a machine generated this*, *this
was not sent to you*, *you have never had anything to do with this sender*, or
*you told me so*. **No rule asserts "this is unimportant"**, because that is
judgement.

And the model is structurally unable to hide anything:

> It sorts into kinds; it has no 'slop' verdict and no 'hide' field. A wrong
> kind puts a row lower on a page. A wrong hide is an invisible deletion whose
> failure has no signature anywhere — the tab looks healthy and a professor's
> email is simply gone.

The counts of what was filtered are always rendered, never a silent zero. *A
filter you cannot audit is a filter you cannot trust.*

### Vouching

A professor mailing the class through a course-site relay arrives with five
bulk headers and broken DMARC alignment — and it is precisely the mail that
carries coursework. Three independent rescues:

1. **You have written to them.** One header-only sweep of `\Sent`, cached daily. A stranger can forge a display name, a domain, and every `Authentication-Results` line. What they cannot forge is you having emailed them first.
2. **They teach you** — addresses read off the `class.md` files.
3. **The subject names one of your classes.** This one needs no bookkeeping, so it still fires when nobody wrote the address down.

Ordering matters and is the whole design: what *you* said beats what the
headers say, in both directions, and nothing you said is permanent.

Message handles are keyed on **content**, not `Message-ID`. `Message-ID` is a
header the sender writes, so keying on it would let a sender replay the id of
something already judged harmless and inherit its verdict.

## WHOOP

Refresh-token rotation done properly, which is fiddly enough to be worth
noting: persist the new token atomically *before* using the access token,
`flock` so two timers cannot refresh concurrently, and retry 5xx with the
**same** refresh token rather than burning a fresh one.

Also one pure-operations trap: Cloudflare fronts WHOOP and answers urllib's
default User-Agent with `403 error code: 1010`. It reads exactly like a bad
credential and is not one — the request never reaches WHOOP at all.
