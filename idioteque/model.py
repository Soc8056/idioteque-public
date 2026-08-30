"""Model client. OpenAI-compatible seam (MOD-1): the provider is a URL and
the model is a config string. Every call is run-logged (P-34).
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request

from . import config, store


class ModelUnavailable(Exception):
    """Raised on auth/quota/network failure. The loop degrades per LAW-7:
    capture still works, replies get honest."""

    def __init__(self, msg: str, code: int | None = None):
        super().__init__(msg)
        self.code = code


def _once(model: str, body: dict, phash: str) -> dict:
    """One HTTP call. Raises ModelUnavailable on anything that isn't a
    well-formed completion, including a 200 that carries an error body —
    OpenRouter returns rate limits that way and the KeyError it produced
    used to escape the loop as a crash."""
    req = urllib.request.Request(
        config.OPENROUTER_URL, data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
                 "Content-Type": "application/json",
                 "HTTP-Referer": "https://idioteque.local",
                 "X-Title": "Idioteque"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:300]
        store.log_run(model, phash, {}, None, 0, 0, err=f"{e.code}: {detail}")
        raise ModelUnavailable(f"model call failed ({e.code})", e.code)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
        store.log_run(model, phash, {}, None, 0, 0, err=str(e))
        raise ModelUnavailable("model unreachable")

    if "choices" not in resp or not resp["choices"]:
        err = resp.get("error") or {}
        code = err.get("code")
        detail = json.dumps(err)[:300] or "no choices in response"
        store.log_run(model, phash, {}, None, 0, 0, err=f"200-body error: {detail}")
        raise ModelUnavailable(f"model returned no completion ({detail})", code)

    usage = resp.get("usage", {})
    choice = resp["choices"][0]["message"]
    store.log_run(model, phash,
                  {"tool_calls": [t["function"]["name"]
                                  for t in choice.get("tool_calls") or []]},
                  choice.get("content"),
                  usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
    return choice


def chat(messages: list[dict], tools: list[dict] | None = None,
         model: str | None = None) -> dict:
    """Try the workhorse, back off once on a rate limit, then fall through
    the configured alternates. Free-tier daily caps are the normal failure
    here, not an exception — a single stalled provider must not take the
    whole thread down (P-28)."""
    chain = [model] if model else config.MODEL_CHAIN
    last: ModelUnavailable | None = None

    for i, m in enumerate(chain):
        body = {"model": m, "messages": messages}
        if tools:
            body["tools"] = tools
        if config.REASONING_EFFORT:
            body["reasoning"] = {"effort": config.REASONING_EFFORT}
        phash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()
                               ).hexdigest()[:16]
        for attempt in range(2):
            try:
                return _once(m, body, phash)
            except ModelUnavailable as e:
                last = e
                if e.code in (429, 502, 503) and attempt == 0:
                    time.sleep(config.RATE_LIMIT_BACKOFF_S)
                    continue
                break

    raise last or ModelUnavailable("no model configured")
