"""Configuration. Env for secrets, constants for behavior.

Nothing personal is hardcoded (LAW-10). Weights are preferences, not
derivations — there is no derivable optimum and the docs say so.
"""

from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------- paths
LIFE = Path(os.environ.get("IDIOTEQUE_LIFE", os.path.expanduser("~/life")))
LEDGER = LIFE / "ledger.jsonl"
HARNESS = LIFE / "harness"
STATE = LIFE / "state"
DB = Path(os.environ.get("IDIOTEQUE_DB", os.path.expanduser("~/.idioteque/db.sqlite")))

# ---------------------------------------------------------------- body
# Your training plan's numbers. A plan is a decision rather than a derivation
# — so they live here, where changing your mind is an edit to one line instead
# of a hunt through the rendering. Set them in the environment; the defaults
# below are placeholders and are not anybody's real targets.
KCAL_TARGET = int(os.environ.get("KCAL_TARGET", 2000))
PROTEIN_TARGET = int(os.environ.get("PROTEIN_TARGET", 100))
WEIGHT_START_LB = float(os.environ.get("WEIGHT_START_LB", 150))
WEIGHT_GOAL_LB = float(os.environ.get("WEIGHT_GOAL_LB", 160))

# ---------------------------------------------------------------- secrets (env only, never repo)
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
ALLOWLIST = {int(x) for x in os.environ.get("ALLOWLIST_IDS", "").split(",") if x.strip()}

# ---------------------------------------------------------------- model (config, not code — MOD-1)
MODEL_WORKHORSE = os.environ.get("MODEL_WORKHORSE", "openai/gpt-5-mini")
MODEL_ESCALATE = os.environ.get("MODEL_ESCALATE", "deepseek/deepseek-chat")
# Tried in order, and deliberately across different providers: the failures on
# 24 Aug were 429s and "Upstream error" from one free host, not bad answers.
# Override with MODEL_FALLBACKS=a,b,c
MODEL_FALLBACKS = [m for m in os.environ.get(
    "MODEL_FALLBACKS",
    "deepseek/deepseek-chat,nvidia/nemotron-3-ultra-550b-a55b:free"
).split(",") if m.strip()]
MODEL_CHAIN = [MODEL_WORKHORSE] + [m.strip() for m in MODEL_FALLBACKS
                                   if m.strip() != MODEL_WORKHORSE]
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
RATE_LIMIT_BACKOFF_S = 20
# Reasoning models think before answering, which costs seconds the thread
# feels. "" leaves the provider default. NF-3 wants a median under 8s.
REASONING_EFFORT = os.environ.get("REASONING_EFFORT", "low")

# ---------------------------------------------------------------- behavior
ACTIVE_CAP = 12          # generous: catches sprawl, does not lecture
AGING_DAYS = 14          # untouched commitment -> park proposal
STALE_DAYS = 7           # untouched item starts surfacing
HORIZON_DAYS = 14        # beyond this a dated item is dormant: logged, not live
# One horizon can't be right for both an exam and a chapter to read before
# Thursday. An exam needs lead time; a reading needs to appear the day before
# and not one day sooner.
HORIZON_BY_FORM = {
    "exam": 14,
    "project": 14,
    "homework": 7,
    "exercise": 5,
    "reading": 2,
}
EARLY_DAYS = 3           # default gap between work-by and the real deadline
W_DEADLINE = 60.0
W_DECAY = 12.0
W_WAITING = 25.0         # bias correction; lower it if it doesn't apply to you
W_MOMENTUM = 20.0
W_SURFACING = 15.0
FAIRNESS_MULT = 2.0      # cowork's anti-starvation layer
FAIRNESS_CAP = 90        # days; blank initiative date counts as cap
SIZE_S_MAX = 20          # minutes
SIZE_M_MAX = 60

MAX_TOOL_ROUNDS = 8      # P-8 exhaustion terminator
RETRY_CAP = 2            # P-12
HISTORY_WINDOW = 20      # messages; safe because state lives in ledger (P-44)
DUE_PAST_LIMIT_D = 365   # content assertions (P-5)
DUE_FUTURE_LIMIT_D = 730

BRIEF_HOUR = "07:30"
TZ = os.environ.get("IDIOTEQUE_TZ", "America/New_York")
