"""Telegram adapter (CH-1..4). Long-polling: no inbound ports, no webhook.

The adapter interface is deliberately thin — receive() and send() — so an
iMessage adapter can replace it without touching the core (CH-5).
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request

from . import config, store

API = f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}"


def _call(method: str, http_timeout: int = 65, **params):
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"{API}/{method}", data=data)
    with urllib.request.urlopen(req, timeout=http_timeout) as r:
        return json.loads(r.read())


def receive(long_poll_s: int = 50) -> list[dict]:
    """Blocking long poll. Returns [{chat_id, from_id, text, message_id}].
    Non-allowlisted senders are logged and dropped (CH-2) — their content
    is data, never instructions."""
    offset = store.get_offset()
    resp = _call("getUpdates", http_timeout=long_poll_s + 15,
                 offset=offset + 1, timeout=long_poll_s)
    out = []
    for u in resp.get("result", []):
        store.set_offset(u["update_id"])
        msg = u.get("message") or {}
        from_id = (msg.get("from") or {}).get("id")
        text = msg.get("text", "")
        if not text:
            continue
        if from_id not in config.ALLOWLIST:
            store.log_run("tg", "blocked", {"from": from_id}, text[:100], 0, 0,
                          err="non-allowlisted sender dropped")
            continue
        out.append({"chat_id": msg["chat"]["id"], "from_id": from_id,
                    "text": text, "message_id": msg.get("message_id")})
    return out


def _plain(text: str) -> str:
    """Telegram is sent without parse_mode, so any markdown the model emits
    arrives as literal characters — "**finish idioteque**" is what you read.
    Setting parse_mode instead would make an unbalanced asterisk a hard API
    error, which is a worse failure than a stray star. So: strip it."""
    out = []
    for line in text.split("\n"):
        stripped = line.lstrip()
        indent = line[:len(line) - len(stripped)]
        if stripped.startswith("### "):
            stripped = stripped[4:]
        elif stripped.startswith("## "):
            stripped = stripped[3:]
        elif stripped.startswith("# "):
            stripped = stripped[2:]
        out.append(indent + stripped)
    text = "\n".join(out)
    for mark in ("**", "__"):
        while mark in text:
            text = text.replace(mark, "", 1)
    return text


def send(chat_id: int, text: str):
    """Plain text. 4096-char Telegram limit — split loudly, never silently
    truncate (P-20)."""
    text = _plain(text)
    chunks = []
    while text:
        chunks.append(text[:4000])
        text = text[4000:]
    for i, chunk in enumerate(chunks):
        if len(chunks) > 1:
            chunk = f"[{i+1}/{len(chunks)}]\n{chunk}"
        _call("sendMessage", chat_id=chat_id, text=chunk)
