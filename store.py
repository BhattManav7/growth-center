"""Persistence for serverless hosting (Vercel): an append-only operation log in a hosted Redis (Upstash REST).

Why: a Vercel function cannot keep a SQLite file between invocations. Instead every *mutating* API call is recorded as an
operation {handler, query, body, args, timestamp}. Each function instance keeps a working SQLite copy in /tmp, built from the
bundled original dataset, and on every request catches up by replaying the operations it has not applied yet. Reads stay
local and fast; all SQL features (and the read-only SQL tool of the copilot) keep working unchanged.

Without a Redis configured (local use) this module does nothing and the SQLite file itself is the persistence.

Env (any of these name sets; the Vercel Upstash integration sets the first):
  KV_REST_API_URL / KV_REST_API_TOKEN, UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN, REDIS_REST_URL / REDIS_REST_TOKEN
"""
import json
import os
import sys
import threading
import urllib.request

import db

LOCK = threading.RLock()
KEY = os.environ.get("GC_LOG_KEY", "gc:oplog")


def _cfg():
    url = tok = None
    for u, t in (("KV_REST_API_URL", "KV_REST_API_TOKEN"), ("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"), ("REDIS_REST_URL", "REDIS_REST_TOKEN")):
        if os.environ.get(u) and os.environ.get(t):
            url, tok = os.environ[u], os.environ[t]
            break
    return url, tok


def enabled():
    return bool(_cfg()[0])


def _cmd(*args, timeout=10):
    url, tok = _cfg()
    req = urllib.request.Request(url, data=json.dumps(list(args)).encode("utf8"), method="POST",
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read().decode("utf8"))
    if isinstance(out, dict) and out.get("error"):
        raise RuntimeError(out["error"])
    return out.get("result") if isinstance(out, dict) else out


def applied(con):
    r = con.execute("SELECT value FROM settings WHERE key='oplog_applied'").fetchone()
    return int(r[0]) if r else 0


def set_applied(con, n):
    con.execute("INSERT OR REPLACE INTO settings(key,value) VALUES ('oplog_applied', ?)", (str(n),))


def _replay(con, raw_ops, start, apply_fn):
    for i, raw in enumerate(raw_ops):
        try:
            apply_fn(con, json.loads(raw))
        except Exception as e:                       # an op that cannot replay must not wedge the whole app
            print(f"[store] op {start + i} failed to replay: {e}", file=sys.stderr)
            con.rollback()
        set_applied(con, start + i + 1)
        con.commit()


def rebuild(apply_fn):
    """Throw the working copy away and rebuild it: original dataset + every logged operation."""
    with LOCK:
        db.reset_db()
        con = db.connect()
        try:
            ops = _cmd("LRANGE", KEY, 0, -1) or []
            _replay(con, ops, 0, apply_fn)
        finally:
            con.close()


def sync(apply_fn):
    """Make sure the local working DB exists and has applied every operation in the shared log."""
    db.ensure_db()
    if not enabled():
        return
    with LOCK:
        con = db.connect()
        try:
            have = applied(con)
            n = int(_cmd("LLEN", KEY) or 0)
        finally:
            con.close()
        if n == have:
            return
        if n < have:                                 # log was reset elsewhere
            rebuild(apply_fn)
            return
        con = db.connect()
        try:
            ops = _cmd("LRANGE", KEY, have, n - 1) or []
            _replay(con, ops, have, apply_fn)
        finally:
            con.close()


def record(con, op):
    """Append an operation to the shared log (call BEFORE commit so a failure rolls the change back).
    Returns (new_log_length, applied_before) or None when no remote store is configured."""
    if not enabled():
        return None
    length = int(_cmd("RPUSH", KEY, json.dumps(op, default=str)))
    before = applied(con)
    set_applied(con, length)
    return length, before


def clear_log():
    if enabled():
        _cmd("DEL", KEY)
