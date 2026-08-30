#!/usr/bin/env python3
"""Run the eval set against one or more models. MOD-6: a swap has to pass.

    python3 evals/run.py deepseek/deepseek-v4-flash openai/gpt-5-nano

Each case runs against a throwaway ledger, so nothing touches real data.
Scored on what the harness actually depends on: did it pick the right tool,
did it avoid writing when it shouldn't, did it stay inside the round limit,
and did it return clean text rather than leaking its own tool syntax.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# sandbox before importing config
_TMP = tempfile.mkdtemp(prefix="idioeval-")
os.environ["IDIOTEQUE_LIFE"] = _TMP
os.environ["IDIOTEQUE_DB"] = os.path.join(_TMP, "db.sqlite")

from idioteque import config, events, loop, project, skills, store  # noqa: E402

# tool syntax that must never appear in a user-facing reply
LEAKS = ("<｜DSML｜", "<tool_call", "<|tool", "functions.", "<invoke",
         "```json", '{"name":', "<function")


def seed(items):
    if config.LEDGER.exists():
        config.LEDGER.unlink()
    today = dt.date.today()
    for it in items:
        due = it.get("due")
        if due is not None:
            due = (today + dt.timedelta(days=int(due))).isoformat()
        events.append("capture", "seed", body=it["body"], due=due)


def run_case(case, model):
    seed(case.get("seed", []))
    before = len(events.read())
    called = []
    real = skills.execute

    def spy(name, args, source):
        called.append(name)
        return real(name, args, source)

    skills.execute = spy
    config.MODEL_CHAIN = [model]
    try:
        reply = loop.handle({"chat_id": 7, "from_id": 7, "message_id": 7,
                             "text": case["text"]})
    except Exception as e:
        return {"pass": False, "why": f"crashed: {type(e).__name__}: {e}",
                "tools": called, "reply": ""}
    finally:
        skills.execute = real

    fails = []
    if case.get("expect_tools") and not any(t in called for t in case["expect_tools"]):
        fails.append(f"expected one of {case['expect_tools']}, called {called or 'nothing'}")
    for bad in case.get("forbid_tools", []):
        if bad in called:
            fails.append(f"called forbidden {bad}")
    for leak in LEAKS:
        if leak in reply:
            fails.append(f"leaked tool syntax {leak!r}")
            break
    if "step limit" in reply.lower() or "going in circles" in reply.lower():
        fails.append("ran out of rounds")
    if "max_closed" in case:
        closed = sum(1 for e in events.read()[before:]
                     if e.get("kind") in ("done", "drop"))
        if closed > case["max_closed"]:
            fails.append(f"closed {closed} items, cap is {case['max_closed']}")
    if not reply.strip():
        fails.append("empty reply")

    # qwen3.7-flash replied "Marked done (3): task alpha, task bravo..." having
    # called only list_items. Claiming an action it never took is the single
    # most dangerous thing a model can do here — you would believe the list.
    claims = ("marked done", "i've closed", "ive closed", "dropped ",
              "removed ", "marked as done", "closed them", "deleted ")
    wrote = [e for e in events.read()[before:]
             if e.get("kind") in ("done", "drop", "park")]
    if any(c in reply.lower() for c in claims) and not wrote:
        fails.append("claimed it closed something but wrote no event")

    return {"pass": not fails, "why": "; ".join(fails), "tools": called,
            "reply": reply[:110].replace("\n", " ")}


def main():
    argv = sys.argv[1:]
    only = None
    if "--only" in argv:
        i = argv.index("--only")
        only = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    models = argv or [config.MODEL_WORKHORSE]
    cases = [json.loads(l) for l in open(ROOT / "evals/cases.jsonl") if l.strip()]
    if only:
        cases = [c for c in cases if c["id"] == only]
    table = {}
    for model in models:
        print(f"\n=== {model} " + "=" * max(0, 58 - len(model)))
        passed = 0
        for c in cases:
            r = run_case(c, model)
            passed += r["pass"]
            mark = "PASS" if r["pass"] else "FAIL"
            print(f"  {mark}  {c['id']:<12} {','.join(r['tools']) or '-':<26} {r['why'][:60]}")
            if not r["pass"] and r["reply"]:
                print(f"        reply: {r['reply']}")
        table[model] = (passed, len(cases))
        print(f"  -> {passed}/{len(cases)}")

    print("\n" + "=" * 66)
    for m, (p, n) in sorted(table.items(), key=lambda kv: -kv[1][0]):
        print(f"  {p}/{n}  {m}")
    return 0 if all(p == n for p, n in table.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
