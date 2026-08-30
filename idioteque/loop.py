"""The loop (P-33): deterministic pre -> one bounded model call with tools ->
validation -> effects. Bypass commands run pure code (LAW-7). On model
failure the message is still captured (LAW-3): capture never depends on
intelligence.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

from . import brief, config, events, model, project, publish, rank, skills, store


def _soul() -> str:
    f = config.HARNESS / "SOUL.md"
    return f.read_text() if f.exists() else ""


def _user() -> str:
    f = config.HARNESS / "USER.md"
    return f.read_text() if f.exists() else ""


def _system_prompt() -> str:
    # stable prefix first (P-22, caching); contract last, at the call site
    return (
        f"{_soul()}\n\n{_user()}\n\n"
        "You are Idioteque, a personal agent reached over text. Today is "
        f"{dt.datetime.now().astimezone().strftime('%A %Y-%m-%d %H:%M %Z')}.\n"
        "Use tools for anything that touches the user's commitments. State "
        "facts with dates; never characterize the user's behavior. When "
        "nothing is eligible, say so plainly. Numbers you state must come "
        "from tool results. Keep replies short — this is a text thread, "
        "not a memo. Plain text only: no markdown, no ** or ##, they show up "
        "as literal characters.\n"
        "Items carry a short handle. To close, drop or park anything, pass "
        "its handle to close(item_ids=[...]) — that is exact. If a tool says "
        "there is more than one match, use the handles it listed; never retry "
        "the same call with different wording. For duplicates, call dedupe."
    )


def _numeric_claims_ok(reply: str, evidence: str) -> bool:
    """P-2/LOOP-5: every number >= 2 digits in the reply must appear in the
    evidence (tool results + the user's own message)."""
    nums = set(re.findall(r"\d{2,}", reply))
    return all(n in evidence for n in nums)


def _fallback_capture(msg, reason: str) -> str:
    """Model down or repeatedly invalid: store verbatim, be honest."""
    try:
        events.append("capture", f"tg:{msg['message_id']}",
                      body=msg["text"], needs_triage=True)
        return ("got you — saved that raw, I'll sort it when my brain's "
                "back online. /now and /brief always work.")
    except events.AssertionFailed:
        return "brain's offline for a sec — /now and /brief still work though."



# "yes" must resolve against a stored row, never against the model's reading
# of the transcript (LOOP-6). These lists are deliberately short: anything
# ambiguous falls through and gets asked again rather than guessed.
_YES = {"y", "yes", "yeah", "yep", "yup", "ya", "ok", "okay", "k", "sure",
        "do it", "go", "go ahead", "send it", "confirm", "confirmed",
        "please", "please do", "yes please", "correct", "right", "affirmative"}
_NO = {"n", "no", "nope", "nah", "cancel", "stop", "don't", "dont", "drop it",
       "nevermind", "never mind", "no thanks", "forget it", "scrap it"}


def _yes_no(text: str):
    t = "".join(c for c in text.lower().strip() if c.isalnum() or c.isspace() or c == "'")
    t = " ".join(t.split())
    if t in _YES:
        return True
    if t in _NO:
        return False
    return None


def _resolve_gate(msg, conv, text):
    """Returns a reply if this message answered a pending approval, else None."""
    gate = conv.get("pending_gate")
    if not gate:
        return None
    try:
        expired = dt.datetime.now(dt.timezone.utc) > \
            dt.datetime.fromisoformat(gate["expires"])
    except (KeyError, ValueError):
        expired = True
    if expired:
        conv["pending_gate"] = None
        store.save_conv(msg["chat_id"], conv)
        return None                      # say nothing; treat it as a fresh message

    answer = _yes_no(text)
    if answer is None:
        return None                      # not an answer — let the model handle it

    token = gate["token"]
    conv["pending_gate"] = None
    store.save_conv(msg["chat_id"], conv)

    if answer is False:
        skills.drop_gate(token)
        return "dropped it — nothing was written."

    result = skills.commit_gate(token)
    if result.get("error"):
        return result["error"]
    if result.get("drafted"):
        return (f"saved — it's in your drafts, addressed to {result['name']}. "
                f"nothing sent; open gmail and hit send when you're happy.")
    if result.get("deleted"):
        return f"removed \u201c{result['title']}\u201d from your calendar."
    when = dt.datetime.fromisoformat(result["start"])
    return (f"done — {result['title']} is on your Idioteque calendar, "
            f"{when.strftime('%a %-d %b at %-I:%M%p').replace('AM','am').replace('PM','pm')}.")


def handle(msg: dict) -> str:
    try:
        return _handle(msg)
    finally:
        try:
            publish.write()      # ticking a box on the page must reflect at once
        except Exception:
            import traceback
            traceback.print_exc()


def _handle(msg: dict) -> str:
    text = msg["text"].strip()
    source = f"tg:{msg.get('message_id')}"

    # ---------------- bypass commands: pure code, model never touched (LAW-7)
    if text.startswith("/c "):
        body = text[3:]
        try:
            dup = project.near_duplicate(body)   # look before writing
            events.append("capture", source, body=body)
            if dup:
                it, when = dup["item"], ""
                if it.get("born"):
                    when = f", from {it['born'].strftime('%b %-d')}"
                # a handle you can actually type — never a word cut in half
                handle = it["body"]
                if len(handle) > 24:
                    handle = handle[:24].rsplit(" ", 1)[0]
                return (f"ok — heads up, you already have "
                        f"\u201c{it['body']}\u201d{when}. "
                        f"say \u201cdrop {handle}\u201d if one should go.")
            return "ok"
        except events.AssertionFailed as e:
            return str(e)
    if text.startswith("/i "):
        events.append("idea", source, body=text[3:])
        return "ok (idea)"
    if text == "/start":
        return ("yo. text me anything you're on the hook for and I'll hold it. "
                "/now = what to do, /brief = your day.")
    if text.startswith("/now"):
        m = re.search(r"(\d+)", text)
        return brief.render_now(int(m.group(1)) if m else None)
    if text == "/brief":
        return brief.render_brief()

    # ---------------- conversational path
    conv = store.conv(msg["chat_id"])

    # an outstanding approval is answered in code, before the model is asked
    settled = _resolve_gate(msg, conv, text)
    if settled is not None:
        store.add_history(msg["chat_id"], "user", text)
        store.add_history(msg["chat_id"], "assistant", settled)
        return settled

    history = store.recent_history(msg["chat_id"])
    store.add_history(msg["chat_id"], "user", text)

    messages = ([{"role": "system", "content": _system_prompt()}]
                + history + [{"role": "user", "content": text}])
    tools = skills.openai_tools()
    evidence = text  # user's own numbers are legitimate to repeat
    pending_diff = None
    tried: dict = {}   # call signature -> hash of the answer it gave

    try:
        for _ in range(config.MAX_TOOL_ROUNDS):
            choice = model.chat(messages, tools=tools)
            calls = choice.get("tool_calls") or []
            if not calls:
                reply = (choice.get("content") or "").strip()
                if pending_diff:
                    # On 25 Aug the model rendered "!! REPEATS EVERY DAY" as
                    # "(repeats daily)" mid-sentence, on an event the user had
                    # just said must not recur. What you are approving is not
                    # the model's summary of the change; it is the change.
                    diff, confirm = pending_diff
                    reply = "\n\n".join(
                        x for x in (reply, diff,
                                    confirm or "reply yes to go ahead, no to drop it")
                        if x).strip()
                if not reply:
                    reply = _fallback_capture(msg, "empty model reply")
                elif not _numeric_claims_ok(reply, evidence):
                    # one strategy-changing retry (P-12), then template
                    messages.append({"role": "assistant", "content": reply})
                    messages.append({"role": "user", "content":
                                     "A number in that reply isn't in the tool "
                                     "results. Restate using only numbers that "
                                     "appear in them."})
                    choice2 = model.chat(messages, tools=None)
                    reply2 = (choice2.get("content") or "").strip()
                    reply = reply2 if _numeric_claims_ok(reply2, evidence) \
                        else brief.render_now(None)
                store.add_history(msg["chat_id"], "assistant", reply)
                store.save_conv(msg["chat_id"], conv)
                return reply

            messages.append({"role": "assistant", "content": choice.get("content"),
                             "tool_calls": calls})
            for call in calls:
                name = call["function"]["name"]
                try:
                    args = json.loads(call["function"]["arguments"] or "{}")
                except ValueError:
                    args = {}
                sig = (name, json.dumps(args, sort_keys=True))
                result = skills.execute(name, args, source)

                # P-9 futility, measured on the ANSWER rather than on the
                # ledger. The ledger was a bad proxy: a proposal tool writes
                # nothing by design, so two legitimate schedule() calls always
                # looked like a loop and the turn was killed — which is
                # exactly what happened to "add a one-off 7pm appointment" on
                # 25 Aug, twice. The real question is whether asking again
                # could tell us anything new, and if the same call returns a
                # byte-identical answer, it cannot.
                rhash = hashlib.sha256(
                    json.dumps(result, sort_keys=True, default=str).encode()
                ).hexdigest()
                if tried.get(sig) == rhash:
                    return (f"I called {name} twice and got the same answer "
                            f"both times, so asking a third time won't help. "
                            f"Nothing was lost. Tell me which item you mean?")
                tried[sig] = rhash
                if name in ("capture", "close") and result.get("ok"):
                    conv.setdefault("recent_refs", []).append(result.get("id"))
                if result.get("gate"):
                    # carry the tool's own confirm wording — "write it" is the
                    # wrong verb on a deletion
                    pending_diff = (result.get("diff"), result.get("confirm"))
                    conv["pending_gate"] = {
                        "token": result["gate"], "action": name,
                        "expires": (dt.datetime.now(dt.timezone.utc)
                                    + dt.timedelta(minutes=skills.GATE_TTL_MIN)
                                    ).isoformat()}
                    store.save_conv(msg["chat_id"], conv)
                evidence += json.dumps(result)
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": json.dumps(result)})
        # Out of rounds. Say what was actually attempted — "tell me again more
        # directly" gave the user nothing to act on and no idea what happened.
        attempted = []
        for n, _a in tried:
            if n not in attempted:
                attempted.append(n)
        return ("that took more steps than I allow myself and I stopped rather "
                f"than keep going. I got as far as: {', '.join(attempted) or 'nothing'}. "
                "Nothing was written that shouldn't have been. "
                "Try one thing at a time?")
    except model.ModelUnavailable as e:
        return _fallback_capture(msg, str(e))
