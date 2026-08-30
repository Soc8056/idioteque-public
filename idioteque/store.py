"""SQLite: conversation state, run log, poll offset. VPS-local, rebuildable.

Conversation state is explicit (P-14): 'yes' resolves against this table,
never against the model's reading of the transcript.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS conv (
  chat_id INTEGER PRIMARY KEY,
  recent_refs TEXT DEFAULT '[]',
  pending_gate TEXT,               -- json {token, action, expires} | null
  miss_streak INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runlog (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT DEFAULT (datetime('now')),
  model TEXT, prompt_hash TEXT, tools TEXT, output TEXT,
  tokens_in INTEGER, tokens_out INTEGER, err TEXT
);
CREATE TABLE IF NOT EXISTS history (
  chat_id INTEGER, ts TEXT DEFAULT (datetime('now')),
  role TEXT, content TEXT
);
"""


_CONN: sqlite3.Connection | None = None


def db() -> sqlite3.Connection:
    """One connection per process, reused.

    `with sqlite3.connect(...) as c` commits — it does NOT close. Opening a
    fresh connection per call therefore leaked one file descriptor per
    store access, and the serve loop touches the store on every poll. At
    the 1024-fd soft limit sqlite starts reporting "unable to open database
    file" and the bot goes silent. Hence: reuse.

    WAL so the timer processes (alarms, brief, sync) read while serve
    writes; a busy timeout so they queue instead of erroring.
    """
    global _CONN
    if _CONN is None:
        config.DB.parent.mkdir(parents=True, exist_ok=True)
        _CONN = sqlite3.connect(config.DB, timeout=30, check_same_thread=False)
        _CONN.execute("PRAGMA journal_mode=WAL")
        _CONN.execute("PRAGMA synchronous=NORMAL")
        _CONN.executescript(_SCHEMA)
    return _CONN


def get_offset() -> int:
    with db() as c:
        row = c.execute("SELECT v FROM kv WHERE k='tg_offset'").fetchone()
        return int(row[0]) if row else 0


def set_offset(v: int):
    with db() as c:
        c.execute("INSERT INTO kv(k,v) VALUES('tg_offset',?) "
                  "ON CONFLICT(k) DO UPDATE SET v=?", (str(v), str(v)))


def kv_get(k: str, default=None):
    with db() as c:
        row = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def kv_set(k: str, v):
    with db() as c:
        c.execute("INSERT INTO kv(k,v) VALUES(?,?) "
                  "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))


def beat():
    """serve is alive and talking to Telegram. The watchdog reads this."""
    kv_set("heartbeat", dt.datetime.now(dt.timezone.utc).isoformat())


def conv(chat_id: int) -> dict:
    with db() as c:
        row = c.execute("SELECT recent_refs, pending_gate, miss_streak "
                        "FROM conv WHERE chat_id=?", (chat_id,)).fetchone()
    if not row:
        return {"recent_refs": [], "pending_gate": None, "miss_streak": 0}
    return {"recent_refs": json.loads(row[0] or "[]"),
            "pending_gate": json.loads(row[1]) if row[1] else None,
            "miss_streak": row[2] or 0}


def save_conv(chat_id: int, state: dict):
    with db() as c:
        c.execute(
            "INSERT INTO conv(chat_id, recent_refs, pending_gate, miss_streak) "
            "VALUES(?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
            "recent_refs=excluded.recent_refs, pending_gate=excluded.pending_gate, "
            "miss_streak=excluded.miss_streak",
            (chat_id, json.dumps(state.get("recent_refs", [])[-10:]),
             json.dumps(state["pending_gate"]) if state.get("pending_gate") else None,
             state.get("miss_streak", 0)))


def log_run(model, prompt_hash, tools, output, tin, tout, err=None):
    """P-34: every model call is replayable."""
    with db() as c:
        c.execute("INSERT INTO runlog(model,prompt_hash,tools,output,tokens_in,tokens_out,err) "
                  "VALUES(?,?,?,?,?,?,?)",
                  (model, prompt_hash, json.dumps(tools)[:8000], (output or "")[:8000],
                   tin, tout, err))


def add_history(chat_id, role, content):
    with db() as c:
        c.execute("INSERT INTO history(chat_id,role,content) VALUES(?,?,?)",
                  (chat_id, role, content[:4000]))


def recent_history(chat_id, n=None):
    n = n or config.HISTORY_WINDOW
    with db() as c:
        rows = c.execute("SELECT role, content FROM history WHERE chat_id=? "
                         "ORDER BY rowid DESC LIMIT ?", (chat_id, n)).fetchall()
    return [{"role": r, "content": t} for r, t in reversed(rows)]
