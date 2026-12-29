"""Small SQLite store: drafts, what has been seen/alerted, and dismissed gaps.
Inventory itself always lives in HomeBox."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from . import config

FILES = os.path.join(config.DATA_DIR, "files")


@contextmanager
def conn():
    c = sqlite3.connect(os.path.join(config.DATA_DIR, "sidekick.sqlite"), timeout=20)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    os.makedirs(FILES, exist_ok=True)
    with conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS drafts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, source TEXT, title TEXT,
          status TEXT, error TEXT, data TEXT, file TEXT, filename TEXT, mime TEXT);
        CREATE TABLE IF NOT EXISTS seen_mail(message_id TEXT PRIMARY KEY, at TEXT);
        CREATE TABLE IF NOT EXISTS seen_lines(k TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS alerts(k TEXT PRIMARY KEY, at TEXT);
        CREATE TABLE IF NOT EXISTS skips(item TEXT, gap TEXT, PRIMARY KEY(item, gap));
        CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
        """)
        c.execute("UPDATE drafts SET status='error', error='Interrupted by a restart. Press Try again.' "
                  "WHERE status IN ('processing','saving')")


def now():
    return datetime.now(config.TZ)


def kv_get(k, default=None):
    with conn() as c:
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def kv_set(k, v):
    with conn() as c:
        c.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))


def ai_left():
    return config.MAX_AI_CALLS_PER_DAY - int(kv_get("ai:" + now().date().isoformat(), 0))


def take_ai_call():
    """Counts one AI call against today's limit. Raises when the limit is reached."""
    k = "ai:" + now().date().isoformat()
    with conn() as c:
        c.execute("INSERT INTO kv VALUES(?, '0') ON CONFLICT(k) DO NOTHING", (k,))
        ok = c.execute("UPDATE kv SET v=CAST(v AS INTEGER)+1 WHERE k=? AND CAST(v AS INTEGER)<?",
                       (k, config.MAX_AI_CALLS_PER_DAY)).rowcount
    if not ok:
        raise RuntimeError(f"Daily limit of {config.MAX_AI_CALLS_PER_DAY} AI reads reached. "
                           "Try again tomorrow or raise MAX_AI_CALLS_PER_DAY.")
