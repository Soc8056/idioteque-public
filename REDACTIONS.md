# What was removed, and what was not

This repo is generated from a private one that is running against a real
person's life. The rule applied was: **keep every line that is structure,
remove every line that is data.**

Nothing was rewritten to look better. If a comment says the design failed on
24 August and explains how, that comment is still here.

## Removed entirely

| | |
|---|---|
| **The skincare tab** (`web/index.html`, ~180 lines) | A product shelf, a phase-in schedule, and a builder that computes tonight's routine from the day and the week number. Entirely one person's medical-adjacent protocol, with no architecture in it beyond "a tab can be fully static". The tab still exists and renders a note explaining this. |
| **The plan prose** (`PLAN` in `web/index.html`) | The argument behind the training numbers, written to the person following it. Replaced with two placeholder entries showing the shape. |

## Replaced with synthetic data of the same shape

| | |
|---|---|
| `deploy/web/mail-tab-demo.html` | The fixture was a real snapshot of an inbox — real names, real addresses, real subject lines. Now invented rows with the same fields. The renderer cannot tell the difference. |
| `FOOD` and `PROGRAM` in `web/index.html` | The real shelf and two real training programs. Now `example meal a`, `Example press`. The grouping and the day keys are unchanged, because those are the part the code depends on. |
| Body targets in `config.py` | `KCAL_TARGET`, `PROTEIN_TARGET`, `WEIGHT_START_LB`, `WEIGHT_GOAL_LB` are now round placeholder numbers. They were always environment-overridable; only the defaults changed. |
| `deploy/life-template/initiatives/` | The directory names were the owner's actual projects. Now `school`, `work`, `health`, `personal`, `side-project`. These are examples — you rename them to yours. |
| Names, addresses and course codes in `tests/` | One test decodes an RFC 2047 encoded header and needed a non-ASCII name to be meaningful; it now uses an invented one. Every `@` address is now `school.edu`, `x.edu` or `example.com`. Course codes are `ART-101`, `BIO-101`, `PSY-101`. |
| A nickname in `evals/cases.jsonl` and two tool descriptions | Someone's actual name, used as an example in a docstring. |

## Never in the repository to begin with

Worth stating, because it is the design and not a scrub:

- **No secrets.** Every credential is read from the environment. `deploy/env.template` is the complete list of what you need to fill in, and every value in it is blank.
- **No ledger.** The event log, the notes, the initiatives, the SQLite index — none of it is in this repo or in the private one. It lives in a separate repository on the server, and the mail cache is deliberately kept outside even that, because the life repo syncs to an off-site backup and a rolling copy of an inbox should not.
- **No server identity.** No hostname, no IP, no user, no SSH key.
- **No personal content in the Python.** `config.py` opens by saying nothing personal is hardcoded, and that held up — the scrub of the 5,500 lines of Python found four docstring examples and a set of course codes, and nothing else.

## One known failure

`tests/test_core.py::TestCoursework::test_parser_keeps_category_and_unescapes_entities`
fails — it asserts a UTC-to-local date conversion lands on 2 September and
gets 1 September. **This failure is inherited; it fails identically in the
private repo** and is not an artefact of publishing. It is left in place
rather than quietly deleted, because a repo that hides its one red test is
lying about the other 236.

`236 passed, 1 failed`.

## One correction made for the public edition

`deploy/env.template` was incomplete in the private repo — it was missing
`MAIL_USER`, `MAIL_APP_PASSWORD`, `MAIL_IMAP_HOST`, `WHOOP_CLIENT_ID` and
`WHOOP_CLIENT_SECRET`, and still listed a dead `WEB_REPO` from before state
publishing moved off git. Someone following it would have got a half-working
instance, so it has been completed and grouped here. That is the only
behavioural difference between this repo and the one that is running.
